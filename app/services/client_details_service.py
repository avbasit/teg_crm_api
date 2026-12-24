"""A client's address and parent details, kept on their contact (contracts phase C0).

They live on the contact (the real person), so every enquiry from the same person
shares them. Staff edit them from a lead; a lead with no contact yet gets one.
Nothing here is required until a contract is issued (checked in phase C1).
"""

import uuid

from fastapi import Request
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.leads import Activity, Contact, Lead
from app.repositories.audit_repository import add_audit_log
from app.schemas.leads import ClientDetails, ClientDetailsOut
from app.services import intake_service
from app.services.access import CurrentUser
from app.services.intake_service import now_utc
from app.services.lead_service import get_lead

ADDRESS_FIELDS = ("address", "address_country")
GUARDIAN_FIELDS = (
    "guardian_name",
    "guardian_relationship",
    "guardian_email",
    "guardian_phone",
    "guardian_id_number",
)
FIELDS = ADDRESS_FIELDS + GUARDIAN_FIELDS


async def _out(session: AsyncSession, lead: Lead, contact: Contact | None) -> ClientDetailsOut:
    if contact is None:
        return ClientDetailsOut()
    others = await session.scalar(
        select(func.count())
        .select_from(Lead)
        .where(Lead.contact_id == contact.id, Lead.id != lead.id, Lead.deleted_at.is_(None))
    )
    return ClientDetailsOut(
        **{field: getattr(contact, field) for field in FIELDS}, shared_with=others or 0
    )


async def get_details(
    session: AsyncSession, current: CurrentUser, lead_id: uuid.UUID
) -> ClientDetailsOut:
    """The lead's client details (empty when the lead has no contact yet)."""
    lead = await get_lead(session, current, lead_id)
    contact = await session.get(Contact, lead.contact_id) if lead.contact_id else None
    return await _out(session, lead, contact)


async def update_details(
    session: AsyncSession,
    request: Request,
    current: CurrentUser,
    lead_id: uuid.UUID,
    data: ClientDetails,
) -> ClientDetailsOut:
    """Replace the client's address and parent details; logs which parts changed, not values."""
    lead = await get_lead(session, current, lead_id)
    contact = await session.get(Contact, lead.contact_id) if lead.contact_id else None
    if contact is None:
        await intake_service.link_contact(session, lead, None, [])
        contact = await session.get(Contact, lead.contact_id)
        assert contact is not None
    values = data.model_dump()
    if values["guardian_email"]:
        values["guardian_email"] = values["guardian_email"].lower()
    changed = [field for field in FIELDS if getattr(contact, field) != values[field]]
    if changed:
        for field in changed:
            setattr(contact, field, values[field])
        parts = []
        if any(field in ADDRESS_FIELDS for field in changed):
            parts.append("address")
        if any(field in GUARDIAN_FIELDS for field in changed):
            parts.append("parent")
        session.add(
            Activity(
                organization_id=lead.organization_id,
                lead_id=lead.id,
                user_id=current.user.id,
                type="edit",
                occurred_at=now_utc(),
                meta={"client_details": parts},
            )
        )
        add_audit_log(
            session,
            organization_id=current.organization_id,
            actor_user_id=current.user.id,
            entity_type="contact",
            entity_id=contact.id,
            action="client_details_update",
            changes={"fields": changed, "lead_id": str(lead.id)},
            request=request,
        )
        await session.commit()
    return await _out(session, lead, contact)
