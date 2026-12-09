import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.security import OAuth2PasswordRequestForm
from sqlalchemy import select

from crm_core.db import DbSession
from crm_core.iam import service
from crm_core.iam.deps import CurrentPrincipal, Principal, require
from crm_core.iam.models import Permission, Role, User
from crm_core.iam.schemas import (
    MeRead,
    PermissionRead,
    RoleCreate,
    RolePermissionsUpdate,
    RoleRead,
    Token,
    UserCreate,
    UserRead,
    UserUpdate,
)
from crm_core.iam.security import create_access_token

auth_router = APIRouter(prefix="/auth", tags=["auth"])
users_router = APIRouter(prefix="/users", tags=["users"])
roles_router = APIRouter(tags=["roles"])


def _bad_request(exc: service.IamError) -> HTTPException:
    return HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))


# --- auth --------------------------------------------------------------------------------


@auth_router.post("/login", response_model=Token)
def login(db: DbSession, form: Annotated[OAuth2PasswordRequestForm, Depends()]) -> Token:
    """OAuth2 password flow: send `username` (= email) and `password` as form fields."""
    user = service.authenticate(db, form.username, form.password)
    if user is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Incorrect email or password",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return Token(access_token=create_access_token(str(user.id)))


@auth_router.get("/me", response_model=MeRead)
def me(principal: CurrentPrincipal) -> MeRead:
    data = UserRead.model_validate(principal.user).model_dump()
    return MeRead(**data, permissions=sorted(principal.permissions))


# --- users -------------------------------------------------------------------------------


def _get_user_or_404(db: DbSession, user_id: uuid.UUID) -> User:
    user = db.get(User, user_id)
    if user is None:
        raise HTTPException(status_code=404, detail="User not found")
    return user


@users_router.get("", response_model=list[UserRead])
def list_users(
    db: DbSession, _: Annotated[Principal, Depends(require("users.read"))]
) -> list[User]:
    return list(db.scalars(select(User).order_by(User.full_name)))


@users_router.post("", response_model=UserRead, status_code=status.HTTP_201_CREATED)
def create_user(
    db: DbSession,
    body: UserCreate,
    principal: Annotated[Principal, Depends(require("users.manage"))],
) -> User:
    if body.is_superuser and not principal.user.is_superuser:
        raise HTTPException(status_code=403, detail="Only a superuser can create a superuser")
    try:
        return service.create_user(db, **body.model_dump())
    except service.IamError as exc:
        raise _bad_request(exc) from exc


@users_router.patch("/{user_id}", response_model=UserRead)
def update_user(
    db: DbSession,
    user_id: uuid.UUID,
    body: UserUpdate,
    _: Annotated[Principal, Depends(require("users.manage"))],
) -> User:
    user = _get_user_or_404(db, user_id)
    try:
        return service.update_user(db, user, **body.model_dump(exclude_unset=True))
    except service.IamError as exc:
        raise _bad_request(exc) from exc


# --- roles & permissions -----------------------------------------------------------------


@roles_router.get("/roles", response_model=list[RoleRead])
def list_roles(
    db: DbSession, _: Annotated[Principal, Depends(require("roles.read"))]
) -> list[Role]:
    return list(db.scalars(select(Role).order_by(Role.name)))


@roles_router.post("/roles", response_model=RoleRead, status_code=status.HTTP_201_CREATED)
def create_role(
    db: DbSession,
    body: RoleCreate,
    _: Annotated[Principal, Depends(require("roles.manage"))],
) -> Role:
    try:
        return service.create_role(db, **body.model_dump())
    except service.IamError as exc:
        raise _bad_request(exc) from exc


@roles_router.put("/roles/{role_id}/permissions", response_model=RoleRead)
def set_role_permissions(
    db: DbSession,
    role_id: uuid.UUID,
    body: RolePermissionsUpdate,
    _: Annotated[Principal, Depends(require("roles.manage"))],
) -> Role:
    role = db.get(Role, role_id)
    if role is None:
        raise HTTPException(status_code=404, detail="Role not found")
    try:
        return service.set_role_permissions(db, role, body.permissions)
    except service.IamError as exc:
        raise _bad_request(exc) from exc


@roles_router.get("/permissions", response_model=list[PermissionRead])
def list_permissions(
    db: DbSession, _: Annotated[Principal, Depends(require("roles.read"))]
) -> list[Permission]:
    return list(db.scalars(select(Permission).order_by(Permission.module, Permission.code)))
