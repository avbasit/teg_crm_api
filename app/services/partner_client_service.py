"""B2B phase B2: partners register clients; first registration keeps the client.

Every registration is checked against all leads and contacts (any source) by phone
(E.164) and email. A match is *live* while there has been activity on that lead within
the protection window (``b2b.protection_months``, default 12): every logged activity
moves ``leads.last_activity_at``, so it restarts the clock with no extra bookkeeping.

* No live match: a new lead (source ``partner``, unassigned, no round-robin) credited
  to the partner.
* Live match held by a partner: a *duplicate_partner* claim; the first partner keeps it.
* Live match that is TEG's own: a *duplicate_direct* claim; TEG keeps it.

The partner is only ever told "Already registered with TEG" - never who holds the
client or any detail of the existing record. Staff resolve claims (confirm, or override
with a reason; every override is in the audit log).
"""

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from fastapi import Request
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.dates import add_months
from app.core.errors import AppError, conflict, invalid, not_found
from app.core.phone import normalise_phone
from app.models.configuration import LeadStatus, Program
from app.models.identity import User
from app.models.leads import Activity, Lead
from app.models.organization import Organization
from app.models.partners import (
    ENGAGEMENT_LABEL,
    Partner,
    PartnerClientRegistration,
    PartnerEngagement,
    PartnerEngagementProgram,
)
from app.repositories.audit_repository import add_audit_log
from app.services import intake_service, lead_service
from app.services.access import CurrentUser
from app.services.partner_auth_service import PartnerContext
from app.services.partner_service import b2b_settings

ALREADY_REGISTERED = "already_registered"


def _now() -> datetime:
    return datetime.now(UTC)


def protection_months(org: Organization) -> int:
    """How long a client stays with whoever registered it, after the last activity."""
    return int(b2b_settings(org)["protection_months"])


def protected_until(lead: Lead, months: int) -> datetime:
    """When the hold on this lead lapses: its last activity (or start) plus the window."""
    start = max(
        d
        for d in (lead.created_at, lead.partner_registered_at, lead.last_activity_at)
        if d is not None
    )
    moved = add_months(start.date(), months)
    return start.replace(year=moved.year, month=moved.month, day=moved.day)


# --- Registering ---------------------------------------------------------------------------


@dataclass
class ClientIn:
    """What the partner enters (already validated by the schema)."""

    full_name: str
    phone: str
    email: str
    nationality: str
    residence_country: str
    program_id: uuid.UUID
    engagement_id: uuid.UUID | None
    budget: str | None
    notes: str | None


async def _active_engagement(
    session: AsyncSession, partner: Partner, engagement_id: uuid.UUID | None
) -> PartnerEngagement:
    active = list(
        (
            await session.scalars(
                select(PartnerEngagement).where(
                    PartnerEngagement.partner_id == partner.id,
                    PartnerEngagement.status == "active",
                )
            )
        ).all()
    )
    if engagement_id is None:
        if len(active) != 1:
            raise invalid("engagement_required", "Choose which engagement this client comes under.")
        return active[0]
    for engagement in active:
        if engagement.id == engagement_id:
            return engagement
    raise invalid("engagement_inactive", "That engagement isn't active.")


async def _matches(
    session: AsyncSession, organization_id: uuid.UUID, phone: str, email: str
) -> tuple[list[Lead], list[str]]:
    """Every lead of this person (by phone or email, or their contact record), and the keys."""
    leads: dict[uuid.UUID, Lead] = {}
    keys: set[str] = set()
    for column, value, key in ((Lead.phone_e164, phone, "phone"), (Lead.email, email, "email")):
        rows = (
            await session.scalars(
                select(Lead).where(
                    Lead.organization_id == organization_id,
                    Lead.deleted_at.is_(None),
                    column == value,
                )
            )
        ).unique()
        for lead in rows:
            leads[lead.id] = lead
            keys.add(key)
    contact = await intake_service.find_contact(session, organization_id, phone, email)
    if contact is not None:
        for lead in await intake_service.earlier_leads(session, contact.id):
            leads.setdefault(lead.id, lead)
        keys.add("phone" if contact.phone_e164 == phone else "email")
    return sorted(leads.values(), key=lambda lead: lead.created_at), sorted(keys)


async def register(
    session: AsyncSession, request: Request, context: PartnerContext, data: ClientIn
) -> PartnerClientRegistration:
    """Register one client for the signed-in partner (see the module docstring).

    Raises:
        AppError: 403 partner not active, 409 the partner already holds this client,
            422 bad programme, engagement or contact details.
    """
    partner = context.partner
    if partner.status != "active":
        raise AppError(
            403, "partner_not_active", "Your partnership must be active to register clients."
        )
    engagement = await _active_engagement(session, partner, data.engagement_id)
    allowed = await session.scalar(
        select(PartnerEngagementProgram.program_id).where(
            PartnerEngagementProgram.engagement_id == engagement.id,
            PartnerEngagementProgram.program_id == data.program_id,
        )
    )
    if allowed is None:
        raise invalid("programme_not_in_agreement", "That programme isn't in your agreement.")
    raw_phone = data.phone.strip()
    if not raw_phone.startswith(("+", "00")):
        raise invalid("phone_country_code", "Include the country code, e.g. +971 50 123 4567.")
    phone = normalise_phone(
        raw_phone.replace("00", "+", 1) if raw_phone.startswith("00") else raw_phone
    )
    if phone is None or phone.e164 is None:
        raise invalid("invalid_phone", "Enter a valid phone number with its country code.")
    email = data.email.strip().lower()
    org = await session.get(Organization, partner.organization_id)
    assert org is not None
    months = protection_months(org)
    now = _now()

    matches, keys = await _matches(session, partner.organization_id, phone.e164, email)
    live = [lead for lead in matches if protected_until(lead, months) > now]
    if any(lead.partner_id == partner.id for lead in live):
        raise conflict("already_yours", "You have already registered this client.")

    registration = PartnerClientRegistration(
        organization_id=partner.organization_id,
        partner_id=partner.id,
        engagement_id=engagement.id,
        program_id=data.program_id,
        client_name=data.full_name.strip(),
        phone_e164=phone.e164,
        email=email,
        nationality=data.nationality.strip(),
        residence_country=data.residence_country.strip(),
        budget_text=(data.budget or "").strip() or None,
        notes=(data.notes or "").strip() or None,
        registered_at=now,
        declaration_at=now,
        registered_by_partner_user_id=context.user.id,
        match_keys=keys if live else [],
    )
    if live:
        held = [lead for lead in live if lead.partner_id is not None]
        registration.outcome = "duplicate_partner" if held else "duplicate_direct"
        registration.matched_lead_id = (held or live)[0].id
        session.add(registration)
        await session.commit()
        return registration

    lead = await _create_lead(session, org, partner, engagement, registration, matches, now)
    registration.outcome = "attributed"
    registration.lead_id = lead.id
    registration.name_match_lead_id = await _name_match(session, org, lead, months, now)
    session.add(registration)
    await session.commit()
    return registration


async def _create_lead(
    session: AsyncSession,
    org: Organization,
    partner: Partner,
    engagement: PartnerEngagement,
    registration: PartnerClientRegistration,
    earlier: list[Lead],
    now: datetime,
) -> Lead:
    """The partner's client as a lead: unassigned, in the Partnerships queue (no round-robin)."""
    first, _, last = registration.client_name.partition(" ")
    status = await session.scalar(
        select(LeadStatus).where(
            LeadStatus.organization_id == org.id, LeadStatus.reference == "not_contacted"
        )
    )
    if status is None:
        raise invalid("missing_status", "The 'Not Contacted' status is missing.")
    lead = Lead(
        organization_id=org.id,
        owner_user_id=None,
        program_id=registration.program_id,
        status_id=status.id,
        first_name=first,
        last_name=last.strip() or None,
        email=registration.email,
        phone_raw=registration.phone_e164,
        phone_e164=registration.phone_e164,
        budget_text=registration.budget_text,
        notes=registration.notes,
        source="partner",
        sub_source=partner.code,
        form_answers={
            "Nationality": registration.nationality,
            "Country of residence": registration.residence_country,
        },
        partner_id=partner.id,
        partner_engagement_id=engagement.id,
        partner_registered_at=now,
        times_assigned=0,
    )
    phone = normalise_phone(registration.phone_e164)
    lead.phone_country_code = phone.country_code if phone else None
    contact = await intake_service.find_contact(session, org.id, lead.phone_e164, lead.email)
    previous = earlier or (
        await intake_service.earlier_leads(session, contact.id) if contact else []
    )
    original = await intake_service.link_contact(session, lead, contact, previous)
    session.add(lead)
    await session.flush()
    session.add(
        Activity(
            organization_id=org.id,
            lead_id=lead.id,
            user_id=None,
            type="partner_registered",
            occurred_at=now,
            notes=f"Registered by partner {partner.code} {partner.legal_name or ''}".strip(),
            meta={
                "partner_id": str(partner.id),
                "partner_code": partner.code,
                "engagement": engagement.engagement_type,
            },
        )
    )
    if original is not None:
        session.add(intake_service.duplicate_activity(lead, original, now))
    return lead


async def _name_match(
    session: AsyncSession, org: Organization, lead: Lead, months: int, now: datetime
) -> uuid.UUID | None:
    """Another live lead with exactly the same name (a warning for staff; never blocks)."""
    name = f"{lead.first_name} {lead.last_name or ''}".strip().lower()
    candidates = (
        await session.scalars(
            select(Lead)
            .where(
                Lead.organization_id == org.id,
                Lead.deleted_at.is_(None),
                Lead.id != lead.id,
                func.lower(Lead.full_name) == name,
            )
            .order_by(Lead.created_at)
            .limit(5)
        )
    ).unique()
    for candidate in candidates:
        if protected_until(candidate, months) > now:
            return candidate.id
    return None


# --- Partner's view ------------------------------------------------------------------------


async def partner_clients(session: AsyncSession, context: PartnerContext) -> list[dict[str, Any]]:
    """The partner's registrations, newest first. Claims show only "Already registered"."""
    rows = (
        await session.execute(
            select(
                PartnerClientRegistration,
                Program.name,
                PartnerEngagement.engagement_type,
                Lead.partner_id,
                Lead.partner_milestone,
            )
            .join(Program, Program.id == PartnerClientRegistration.program_id)
            .join(
                PartnerEngagement, PartnerEngagement.id == PartnerClientRegistration.engagement_id
            )
            .outerjoin(Lead, Lead.id == PartnerClientRegistration.lead_id)
            .where(PartnerClientRegistration.partner_id == context.partner_id)
            .order_by(PartnerClientRegistration.registered_at.desc())
            .limit(500)
        )
    ).all()
    return [
        {
            "id": reg.id,
            "client_name": reg.client_name,
            "email": reg.email,
            "phone": reg.phone_e164,
            "programme": programme,
            "engagement_type": engagement_type,
            "registered_at": reg.registered_at,
            "milestone": milestone if lead_partner == context.partner_id else None,
            "status": "registered"
            if lead_partner == context.partner_id
            else "released"
            if reg.outcome == "attributed" and lead_partner is None
            else ALREADY_REGISTERED,
        }
        for reg, programme, engagement_type, lead_partner, milestone in rows
    ]


# --- Staff ---------------------------------------------------------------------------------


async def staff_clients(
    session: AsyncSession,
    current: CurrentUser,
    *,
    partner_id: uuid.UUID | None,
    program_id: uuid.UUID | None,
    search: str | None,
    limit: int,
    offset: int,
) -> tuple[list[dict[str, Any]], int]:
    """Every partner-registered lead, newest first."""
    org = await session.get(Organization, current.organization_id)
    assert org is not None
    months = protection_months(org)
    query = (
        select(Lead, Partner, PartnerEngagement.engagement_type)
        .join(Partner, Partner.id == Lead.partner_id)
        .outerjoin(PartnerEngagement, PartnerEngagement.id == Lead.partner_engagement_id)
        .where(Lead.organization_id == current.organization_id, Lead.deleted_at.is_(None))
    )
    if partner_id:
        query = query.where(Lead.partner_id == partner_id)
    if program_id:
        query = query.where(Lead.program_id == program_id)
    if search:
        like = f"%{search.strip()}%"
        query = query.where(
            or_(Lead.full_name.ilike(like), Lead.email.ilike(like), Lead.phone_e164.ilike(like),
                Partner.legal_name.ilike(like), Partner.code.ilike(like))
        )  # fmt: skip
    total = await session.scalar(select(func.count()).select_from(query.subquery())) or 0
    rows = (
        (
            await session.execute(
                query.order_by(Lead.partner_registered_at.desc().nulls_last())
                .limit(limit)
                .offset(offset)
            )
        )
        .unique()
        .all()
    )
    warnings = set(
        (
            await session.scalars(
                select(PartnerClientRegistration.lead_id).where(
                    PartnerClientRegistration.lead_id.in_([lead.id for lead, _, _ in rows]),
                    PartnerClientRegistration.name_match_lead_id.is_not(None),
                )
            )
        ).all()
    ) if rows else set()  # fmt: skip
    items = [
        {
            "lead_id": lead.id,
            "full_name": lead.full_name,
            "phone": lead.phone_e164,
            "email": lead.email,
            "programme": lead.program.name if lead.program else None,
            "status": lead.status.name,
            "status_color": lead.status.color,
            "owner": lead.owner.full_name if lead.owner else None,
            "partner_id": partner.id,
            "partner_code": partner.code,
            "partner_name": partner.legal_name,
            "engagement_type": engagement_type,
            "registered_at": lead.partner_registered_at,
            "protected_until": protected_until(lead, months),
            "name_warning": lead.id in warnings,
        }
        for lead, partner, engagement_type in rows
    ]
    return items, total


async def claims(session: AsyncSession, current: CurrentUser, state: str) -> list[dict[str, Any]]:
    """Registrations that matched an existing client: pending (default) or resolved."""
    query = (
        select(PartnerClientRegistration, Partner, Program.name, PartnerEngagement.engagement_type)
        .join(Partner, Partner.id == PartnerClientRegistration.partner_id)
        .join(Program, Program.id == PartnerClientRegistration.program_id)
        .join(PartnerEngagement, PartnerEngagement.id == PartnerClientRegistration.engagement_id)
        .where(
            PartnerClientRegistration.organization_id == current.organization_id,
            PartnerClientRegistration.outcome != "attributed",
        )
    )
    if state == "pending":
        query = query.where(PartnerClientRegistration.resolution.is_(None))
    elif state == "resolved":
        query = query.where(PartnerClientRegistration.resolution.is_not(None))
    rows = (
        await session.execute(
            query.order_by(PartnerClientRegistration.registered_at.desc()).limit(300)
        )
    ).all()
    matched_ids = {reg.matched_lead_id for reg, *_ in rows if reg.matched_lead_id}
    leads = {
        lead.id: lead
        for lead in (await session.scalars(select(Lead).where(Lead.id.in_(matched_ids)))).unique()
    } if matched_ids else {}  # fmt: skip
    holder_ids = {lead.partner_id for lead in leads.values() if lead.partner_id}
    holders: dict[uuid.UUID, Partner] = {}
    if holder_ids:
        found = await session.scalars(select(Partner).where(Partner.id.in_(holder_ids)))
        holders = {p.id: p for p in found.all()}
    resolver_ids = {reg.resolved_by_user_id for reg, *_ in rows if reg.resolved_by_user_id}
    resolvers: dict[uuid.UUID, str] = {}
    if resolver_ids:
        users = await session.scalars(select(User).where(User.id.in_(resolver_ids)))
        resolvers = {u.id: u.full_name for u in users.unique()}
    out = []
    for reg, partner, programme, engagement_type in rows:
        lead = leads.get(reg.matched_lead_id) if reg.matched_lead_id else None
        holder = holders.get(lead.partner_id) if lead and lead.partner_id else None
        out.append(
            {
                "id": reg.id,
                "outcome": reg.outcome,
                "client_name": reg.client_name,
                "phone": reg.phone_e164,
                "email": reg.email,
                "match_keys": reg.match_keys,
                "programme": programme,
                "engagement_type": engagement_type,
                "claimant_id": partner.id,
                "claimant_code": partner.code,
                "claimant_name": partner.legal_name,
                "claimed_at": reg.registered_at,
                "matched_lead_id": lead.id if lead else None,
                "matched_name": lead.full_name if lead else None,
                "matched_source": lead.source if lead else None,
                "matched_owner": lead.owner.full_name if lead and lead.owner else None,
                "matched_since": (lead.partner_registered_at or lead.created_at) if lead else None,
                "holder_code": holder.code if holder else None,
                "holder_name": holder.legal_name if holder else None,
                "resolution": reg.resolution,
                "resolution_reason": reg.resolution_reason,
                "resolved_at": reg.resolved_at,
                "resolved_by": resolvers.get(reg.resolved_by_user_id)
                if reg.resolved_by_user_id
                else None,
            }
        )
    return out


async def resolve_claim(
    session: AsyncSession,
    request: Request,
    current: CurrentUser,
    registration_id: uuid.UUID,
    action: str,
    reason: str | None,
) -> None:
    """Confirm the first holder, or override: the claimant gets the client (reason required)."""
    reg = await session.scalar(
        select(PartnerClientRegistration).where(
            PartnerClientRegistration.id == registration_id,
            PartnerClientRegistration.organization_id == current.organization_id,
            PartnerClientRegistration.outcome != "attributed",
        )
    )
    if reg is None:
        raise not_found("Claim")
    if reg.resolution is not None:
        raise conflict("already_resolved", "This claim has already been resolved.")
    reason = (reason or "").strip() or None
    now = _now()
    if action == "override":
        if not reason or len(reason) < 3:
            raise invalid("reason_required", "Give a reason for overriding the attribution.")
        lead = await session.get(Lead, reg.matched_lead_id) if reg.matched_lead_id else None
        if lead is None or lead.deleted_at is not None:
            raise invalid("lead_gone", "The existing client record no longer exists.")
        previous = lead.partner_id
        lead.partner_id = reg.partner_id
        lead.partner_engagement_id = reg.engagement_id
        lead.partner_registered_at = now
        if lead.program_id is None:
            lead.program_id = reg.program_id
        claimant = await session.get(Partner, reg.partner_id)
        session.add(
            Activity(
                organization_id=lead.organization_id,
                lead_id=lead.id,
                user_id=current.user.id,
                type="partner_attribution_changed",
                occurred_at=now,
                notes=f"Credited to partner {claimant.code if claimant else ''}: {reason}",
                meta={
                    "from_partner": str(previous) if previous else None,
                    "to_partner": str(reg.partner_id),
                    "reason": reason,
                },
            )
        )
        lead.last_activity_at = now
        lead.last_activity_note = "Partner attribution changed"
        if lead.owner_user_id and not await lead_service._works_partner_leads(
            session, lead.owner_user_id
        ):  # noqa: SLF001
            # The owner (e.g. an agent) can't see partner clients: back to the Partnerships queue.
            await lead_service._assign(session, current, lead, None, "manual")  # noqa: SLF001
        reg.lead_id = lead.id
    elif action != "confirm":
        raise invalid("invalid_action", "Choose confirm or override.")
    reg.resolution = "overridden" if action == "override" else "confirmed"
    reg.resolution_reason = reason
    reg.resolved_by_user_id = current.user.id
    reg.resolved_at = now
    add_audit_log(
        session,
        organization_id=current.organization_id,
        actor_user_id=current.user.id,
        entity_type="partner_client_registration",
        entity_id=reg.id,
        action=f"claim_{reg.resolution}",
        changes={"lead": [None, str(reg.matched_lead_id)], "reason": [None, reason]},
        request=request,
    )
    await session.commit()


async def lead_partner(session: AsyncSession, lead: Lead) -> dict[str, Any] | None:
    """The "Introduced by" badge for a lead held by a partner."""
    if lead.partner_id is None:
        return None
    partner = await session.get(Partner, lead.partner_id)
    engagement = (
        await session.get(PartnerEngagement, lead.partner_engagement_id)
        if lead.partner_engagement_id
        else None
    )
    if partner is None:
        return None
    return {
        "partner_id": partner.id,
        "code": partner.code,
        "name": partner.legal_name,
        "engagement": ENGAGEMENT_LABEL.get(engagement.engagement_type) if engagement else None,
        "registered_at": lead.partner_registered_at,
    }
