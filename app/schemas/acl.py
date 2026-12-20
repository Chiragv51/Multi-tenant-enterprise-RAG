"""app/schemas/acl.py — Access Control List (ACL) specification and row builder (T11a)."""

from __future__ import annotations

import uuid

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.db.models.document_acl import DocumentACL, PrincipalType


class AclSpec(BaseModel):
    """Specification defining document access boundaries.

    Enforces mutual exclusivity:
    - If tenant_wide is True, user_ids and group_ids must be empty.
    - If user_ids or group_ids are provided, tenant_wide must be False.
    """

    model_config = ConfigDict(populate_by_name=True, extra="forbid")

    tenant_wide: bool = Field(default=False, alias="is_tenant_wide")
    user_ids: list[uuid.UUID] = Field(default_factory=list)
    group_ids: list[uuid.UUID] = Field(default_factory=list)

    @model_validator(mode="after")
    def validate_mutual_exclusivity(self) -> AclSpec:
        # Deduplicate user_ids and group_ids while preserving order
        self.user_ids = list(dict.fromkeys(self.user_ids))
        self.group_ids = list(dict.fromkeys(self.group_ids))

        if self.tenant_wide and (self.user_ids or self.group_ids):
            raise ValueError(
                "Tenant-wide ACL cannot coexist with user or group restrictions."
            )
        if not self.tenant_wide and not self.user_ids and not self.group_ids:
            raise ValueError(
                "Restricted ACL must specify at least one user or group principal."
            )
        return self


def build_acl_rows(
    spec: AclSpec,
    tenant_id: uuid.UUID,
    document_id: uuid.UUID,
) -> list[DocumentACL]:
    """Pure function building DocumentACL database rows from an AclSpec."""
    if spec.tenant_wide:
        if spec.user_ids or spec.group_ids:
            raise ValueError(
                "Tenant-wide ACL cannot coexist with user or group restrictions."
            )
        return [
            DocumentACL(
                tenant_id=tenant_id,
                document_id=document_id,
                principal_type=PrincipalType.tenant,
                user_id=None,
                group_id=None,
            )
        ]

    rows: list[DocumentACL] = []
    seen_users: set[uuid.UUID] = set()
    for uid in spec.user_ids:
        if uid not in seen_users:
            seen_users.add(uid)
            rows.append(
                DocumentACL(
                    tenant_id=tenant_id,
                    document_id=document_id,
                    principal_type=PrincipalType.user,
                    user_id=uid,
                    group_id=None,
                )
            )

    seen_groups: set[uuid.UUID] = set()
    for gid in spec.group_ids:
        if gid not in seen_groups:
            seen_groups.add(gid)
            rows.append(
                DocumentACL(
                    tenant_id=tenant_id,
                    document_id=document_id,
                    principal_type=PrincipalType.group,
                    user_id=None,
                    group_id=gid,
                )
            )

    return rows
