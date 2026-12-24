"""Settings > Contracts: the TEG company and signatory (``organizations.settings.contracts``).

Every client contract names T E G Management Consultancy Co. LLC, Dubai, as the TEG
party (decision 2, 22 Dec 2026). Only the signatory, an active Super Admin, will be
able to countersign (phase C2).
"""

import uuid
from typing import Any

from fastapi import Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.attributes import flag_modified

from app.core.errors import invalid
from app.models.identity import Role, User
from app.models.organization import Organization
from app.repositories.audit_repository import add_audit_log
from app.schemas.contracts import (
    DEFAULT_COMPANY,
    ContractSettingsIn,
    ContractSettingsOut,
    SignatoryOption,
)
from app.services.access import CurrentUser

SETTINGS_KEY = "contracts"


async def _signatories(session: AsyncSession, organization_id: uuid.UUID) -> list[User]:
    return list(
        (
            await session.scalars(
                select(User)
                .join(Role, Role.id == User.role_id)
                .where(
                    User.organization_id == organization_id,
                    User.status == "active",
                    User.archived_at.is_(None),
                    Role.key == "super_admin",
                )
                .order_by(User.full_name)
            )
        ).unique()
    )


def stored(org: Organization) -> dict[str, Any]:
    """The saved values, with the company name defaulted."""
    values = dict((org.settings or {}).get(SETTINGS_KEY) or {})
    values.setdefault("company_name", DEFAULT_COMPANY)
    return values


async def get_settings_out(session: AsyncSession, current: CurrentUser) -> ContractSettingsOut:
    """The TEG party and the signatory choices."""
    org = await session.get(Organization, current.organization_id)
    assert org is not None
    values = stored(org)
    options = await _signatories(session, org.id)
    signatory = next((u for u in options if str(u.id) == values.get("signatory_user_id")), None)
    data = ContractSettingsIn.model_validate(
        {**values, "signatory_user_id": signatory.id if signatory else None}
    )
    return ContractSettingsOut(
        **data.model_dump(),
        signatory_name=signatory.full_name if signatory else None,
        signatory_options=[SignatoryOption(id=u.id, full_name=u.full_name) for u in options],
        complete=bool(data.company_name and data.company_address and signatory),
    )


async def update_settings(
    session: AsyncSession, request: Request, current: CurrentUser, data: ContractSettingsIn
) -> ContractSettingsOut:
    """Save the TEG party; the signatory must be an active Super Admin."""
    org = await session.get(Organization, current.organization_id)
    assert org is not None
    if data.signatory_user_id is not None:
        allowed = {u.id for u in await _signatories(session, org.id)}
        if data.signatory_user_id not in allowed:
            raise invalid("invalid_signatory", "The signatory must be an active Super Admin.")
    before = stored(org)
    after = {
        **data.model_dump(mode="json"),
        "company_name": data.company_name.strip(),
    }
    if after != {key: before.get(key) for key in after}:
        org.settings = {**(org.settings or {}), SETTINGS_KEY: after}
        flag_modified(org, "settings")
        add_audit_log(
            session,
            organization_id=org.id,
            actor_user_id=current.user.id,
            entity_type="organization",
            entity_id=org.id,
            action="contract_settings_update",
            changes={"before": before, "after": after},
            request=request,
        )
        await session.commit()
    return await get_settings_out(session, current)
