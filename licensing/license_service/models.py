"""SQLModel persistence for the licensing service.

The tables use a ``licensing_`` prefix so that a misconfigured shared database
cannot collide with customer tables.  This package owns its own metadata and
never imports models from the customer application.
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import Column, DateTime, ForeignKey, MetaData, String, Text
from sqlmodel import Field, SQLModel

NAMING_CONVENTION = {
    "ix": "ix_%(table_name)s_%(column_0_name)s",
    "uq": "uq_%(table_name)s_%(column_0_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}

metadata = MetaData(naming_convention=NAMING_CONVENTION)


class LicensingBase(SQLModel):
    """Declarative base bound to this service's private metadata."""

    metadata = metadata


class LicensePass(LicensingBase, table=True):
    __tablename__ = "licensing_passes"

    id: str = Field(primary_key=True, max_length=64)
    token_hash: str = Field(
        sa_column=Column(String(64), nullable=False, unique=True),
    )
    days: int = Field(nullable=False)
    release: str = Field(max_length=64, nullable=False)
    note: str | None = Field(default=None, max_length=500)
    status: str = Field(default="issued", max_length=16, nullable=False, index=True)
    issued_by: str | None = Field(default=None, max_length=128)
    issued_at: datetime = Field(
        sa_column=Column(DateTime(timezone=True), nullable=False),
    )
    activated_at: datetime | None = Field(
        default=None,
        sa_column=Column(DateTime(timezone=True), nullable=True),
    )
    expires_at: datetime | None = Field(
        default=None,
        sa_column=Column(DateTime(timezone=True), nullable=True),
    )
    installation_id: str | None = Field(
        default=None,
        sa_column=Column(String(64), nullable=True, index=True),
    )
    entitlement_id: str | None = Field(default=None, max_length=64)
    revoked_at: datetime | None = Field(
        default=None,
        sa_column=Column(DateTime(timezone=True), nullable=True),
    )
    revoked_reason: str | None = Field(default=None, max_length=500)


class LicenseEntitlement(LicensingBase, table=True):
    __tablename__ = "licensing_entitlements"

    id: str = Field(primary_key=True, max_length=64)
    pass_id: str = Field(
        sa_column=Column(
            String(64),
            ForeignKey("licensing_passes.id", ondelete="RESTRICT"),
            nullable=False,
            unique=True,
        ),
    )
    installation_id: str = Field(
        sa_column=Column(String(64), nullable=False, index=True),
    )
    previous_entitlement_id: str | None = Field(default=None, max_length=64)
    kid: str = Field(max_length=64, nullable=False)
    signed_entitlement: str = Field(sa_column=Column(Text, nullable=False))
    days: int = Field(nullable=False)
    release: str = Field(max_length=64, nullable=False)
    issued_at: datetime = Field(
        sa_column=Column(DateTime(timezone=True), nullable=False),
    )
    not_before: datetime = Field(
        sa_column=Column(DateTime(timezone=True), nullable=False),
    )
    expires_at: datetime = Field(
        sa_column=Column(DateTime(timezone=True), nullable=False, index=True),
    )
    created_at: datetime = Field(
        sa_column=Column(DateTime(timezone=True), nullable=False),
    )


class LicenseInstallation(LicensingBase, table=True):
    __tablename__ = "licensing_installations"

    installation_id: str = Field(primary_key=True, max_length=64)
    current_entitlement_id: str | None = Field(default=None, max_length=64)
    current_expires_at: datetime | None = Field(
        default=None,
        sa_column=Column(DateTime(timezone=True), nullable=True, index=True),
    )
    created_at: datetime = Field(
        sa_column=Column(DateTime(timezone=True), nullable=False),
    )
    updated_at: datetime = Field(
        sa_column=Column(DateTime(timezone=True), nullable=False),
    )
    last_seen_at: datetime = Field(
        sa_column=Column(DateTime(timezone=True), nullable=False),
    )


class LicenseIdempotency(LicensingBase, table=True):
    __tablename__ = "licensing_idempotency"

    installation_id: str = Field(primary_key=True, max_length=64)
    request_id: str = Field(primary_key=True, max_length=128)
    operation: str = Field(max_length=16, nullable=False)
    pass_id: str = Field(max_length=64, nullable=False, index=True)
    entitlement_id: str = Field(max_length=64, nullable=False)
    created_at: datetime = Field(
        sa_column=Column(DateTime(timezone=True), nullable=False),
    )
