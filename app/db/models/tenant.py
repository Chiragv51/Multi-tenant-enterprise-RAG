"""Tenant model — the root of every multi-tenant object."""

import enum
import uuid
from datetime import datetime

from sqlalchemy import Boolean, DateTime, Enum, Index, Integer, String, func, text
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.models.base import Base, timestamp_now


class TenantStatus(enum.StrEnum):
    active = "active"
    suspended = "suspended"
    deletion_pending = "deletion_pending"
    deleted = "deleted"


class Tenant(Base):
    __tablename__ = "tenants"

    __table_args__ = (
        # Partial unique index ensuring at most one platform tenant (Migration 0005)
        Index(
            "uq_tenants_is_platform",
            "is_platform",
            unique=True,
            postgresql_where=text("is_platform = true"),
        ),
        # Case-insensitive unique tenant name globally (Migration 0005)
        Index(
            "uq_tenants_lower_name",
            func.lower(func.btrim(text("name"))),
            unique=True,
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
        server_default=text("gen_random_uuid()"),
    )
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    status: Mapped[TenantStatus] = mapped_column(
        Enum(TenantStatus, name="tenant_status"),
        nullable=False,
        server_default=TenantStatus.active.value,
    )
    deleted_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    is_platform: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=text("false")
    )
    plan: Mapped[str] = mapped_column(String(64), nullable=False, server_default="free")
    rate_limit: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default="60"
    )
    created_at: Mapped[datetime] = timestamp_now()

    # Relationships (back-populated from child tables)
    users: Mapped[list["User"]] = relationship(back_populates="tenant")  # noqa: F821
    groups: Mapped[list["Group"]] = relationship(back_populates="tenant")  # noqa: F821
    documents: Mapped[list["Document"]] = relationship(  # noqa: F821
        back_populates="tenant"
    )
