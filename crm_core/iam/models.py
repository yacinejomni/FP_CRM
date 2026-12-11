from sqlalchemy import Column, ForeignKey, String, Table, false
from sqlalchemy.orm import Mapped, mapped_column, relationship

from crm_core.db import Base
from crm_core.mixins import Audited, Timestamped, UUIDPrimaryKey

user_roles = Table(
    "user_roles",
    Base.metadata,
    Column("user_id", ForeignKey("users.id", ondelete="CASCADE"), primary_key=True),
    Column("role_id", ForeignKey("roles.id", ondelete="CASCADE"), primary_key=True),
)

role_permissions = Table(
    "role_permissions",
    Base.metadata,
    Column("role_id", ForeignKey("roles.id", ondelete="CASCADE"), primary_key=True),
    Column(
        "permission_code",
        ForeignKey("permissions.code", ondelete="CASCADE", onupdate="CASCADE"),
        primary_key=True,
    ),
)


class User(UUIDPrimaryKey, Timestamped, Audited, Base):
    __tablename__ = "users"
    __audit_type__ = "user"
    __audit_exclude__ = frozenset({"hashed_password"})  # a change is logged as redacted
    __audit_relationships__ = ("roles",)

    email: Mapped[str] = mapped_column(String(255), unique=True, index=True)
    full_name: Mapped[str] = mapped_column(String(255))
    hashed_password: Mapped[str] = mapped_column(String(255))
    is_active: Mapped[bool] = mapped_column(default=True, server_default="true")
    # Superusers bypass every permission check. Keep it for the technical admin only.
    is_superuser: Mapped[bool] = mapped_column(default=False, server_default=false())

    roles: Mapped[list["Role"]] = relationship(
        secondary=user_roles, back_populates="users", lazy="selectin"
    )


class Role(UUIDPrimaryKey, Timestamped, Audited, Base):
    __tablename__ = "roles"
    __audit_type__ = "role"
    __audit_relationships__ = ("permissions",)

    name: Mapped[str] = mapped_column(String(100), unique=True)
    description: Mapped[str] = mapped_column(String(255), default="", server_default="")
    # System roles (admin, manager, agent) are created by `seed` and can't be deleted.
    is_system: Mapped[bool] = mapped_column(default=False, server_default=false())

    users: Mapped[list[User]] = relationship(secondary=user_roles, back_populates="roles")
    permissions: Mapped[list["Permission"]] = relationship(
        secondary=role_permissions, lazy="selectin"
    )


class Permission(Base):
    """Rows are synced from the `permissions` declared by each loaded module."""

    __tablename__ = "permissions"

    code: Mapped[str] = mapped_column(String(150), primary_key=True)
    description: Mapped[str] = mapped_column(String(255), default="", server_default="")
    module: Mapped[str] = mapped_column(String(100))
