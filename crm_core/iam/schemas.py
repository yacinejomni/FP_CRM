import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator


class Token(BaseModel):
    access_token: str
    token_type: str = "bearer"


class RoleRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str
    description: str
    is_system: bool
    permissions: list[str]

    @field_validator("permissions", mode="before")
    @classmethod
    def _codes(cls, value):
        return sorted(p if isinstance(p, str) else p.code for p in value)


class RoleBrief(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str


class RoleCreate(BaseModel):
    name: str = Field(min_length=2, max_length=100)
    description: str = ""
    permissions: list[str] = []


class RolePermissionsUpdate(BaseModel):
    permissions: list[str]


class PermissionRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    code: str
    description: str
    module: str


class UserRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    email: str  # validated on input only: never fail a read because of stored data
    full_name: str
    is_active: bool
    is_superuser: bool
    roles: list[RoleBrief]
    created_at: datetime


class MeRead(UserRead):
    permissions: list[str]


class UserCreate(BaseModel):
    email: EmailStr
    full_name: str = Field(min_length=1, max_length=255)
    password: str = Field(min_length=8, max_length=128)
    role_ids: list[uuid.UUID] = []
    is_superuser: bool = False


class UserUpdate(BaseModel):
    full_name: str | None = Field(default=None, min_length=1, max_length=255)
    password: str | None = Field(default=None, min_length=8, max_length=128)
    is_active: bool | None = None
    role_ids: list[uuid.UUID] | None = None
