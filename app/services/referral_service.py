"""Partner referral codes (e.g. ABC01).

A code is issued when a partner is approved: the first three letters of its name plus a
running number that is never reused. A client who contacts TEG directly and quotes it
is credited to that partner, exactly as if the partner had registered them (the partner
sees the client, is emailed, and the protection window applies):

* staff enter the code on the lead (``apply_to_lead``), or
* it arrives in a "Referral code" answer on a website, Meta or imported form
  (:class:`IntakeReferral`, used by the intake service).

If the client is already held by *another* partner within the protection window, a
claim goes to Duplicate Claims instead, as for partner registrations. A Super Admin can
change a partner's code.
"""

import re
import unicodedata
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from fastapi import Request
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import conflict, forbidden, invalid, not_found
from app.models.configuration import Program
from app.models.leads import Activity, Lead
from app.models.organization import Organization
from app.models.partners import (
    ENGAGEMENT_TYPES,
    Partner,
    PartnerClientRegistration,
    PartnerEngagement,
    PartnerEngagementProgram,
)
from app.repositories.audit_repository import add_audit_log
from app.services import lead_service, partner_email
from app.services.access import CurrentUser
from app.services.partner_client_service import _matches, protected_until, protection_months

CODE_SHAPE = re.compile(r"^[A-Z0-9]{3,12}$")


def _now() -> datetime:
    return datetime.now(UTC)


def normalise(code: str | None) -> str | None:
    """Upper case without spaces or dashes ("abc-01 " -> "ABC01"); None when empty."""
    cleaned = re.sub(r"[\s\-_.]", "", code or "").upper()
    return cleaned or None


def _prefix(name: str | None) -> str:
    letters = unicodedata.normalize("NFKD", name or "").encode("ascii", "ignore").decode()
    letters = re.sub(r"[^A-Za-z]", "", letters).upper()
    return (letters[:3] or "").ljust(3, "X")


async def ensure_code(session: AsyncSession, partner: Partner) -> str:
    """Give the partner a code if it has none (called when it is approved)."""
    if partner.referral_code:
        return partner.referral_code
    prefix = _prefix(partner.legal_name)
    taken = (
        await session.scalars(
            select(Partner.referral_code).where(
                Partner.organization_id == partner.organization_id,
                Partner.referral_code.ilike(f"{prefix}%"),
            )
        )
    ).all()
    numbers = [int(c[3:]) for c in taken if c and c[3:].isdigit() and c[:3].upper() == prefix]
    partner.referral_code = f"{prefix}{(max(numbers) + 1) if numbers else 1:02d}"
    await session.flush()
    return partner.referral_code


async def partner_by_code(
    session: AsyncSession, organization_id: uuid.UUID, code: str | None
) -> Partner | None:
    """The active partner holding this code, if any."""
    cleaned = normalise(code)
    if not cleaned:
        return None
    return await session.scalar(
        select(Partner).where(
            Partner.organization_id == organization_id,
            func.upper(Partner.referral_code) == cleaned,
            Partner.status == "active",
        )
    )


async def _programmes(session: AsyncSession, partner_id: uuid.UUID) -> list[Program]:
    """Programmes in the partner's active engagements."""
    return list(
        (
            await session.scalars(
                select(Program)
                .join(PartnerEngagementProgram, PartnerEngagementProgram.program_id == Program.id)
                .join(
                    PartnerEngagement,
                    PartnerEngagement.id == PartnerEngagementProgram.engagement_id,
                )
                .where(
                    PartnerEngagement.partner_id == partner_id,
                    PartnerEngagement.status == "active",
                )
                .distinct()
                .order_by(Program.name)
            )
        ).all()
    )


async def _engagement_for(
    session: AsyncSession, partner_id: uuid.UUID, program_id: uuid.UUID | None
) -> PartnerEngagement | None:
    """The partner's active engagement that covers this programme (B2B Collaborator first)."""
    if program_id is None:
        return None
    engagements = (
        await session.scalars(
            select(PartnerEngagement)
            .join(
                PartnerEngagementProgram,
                PartnerEngagementProgram.engagement_id == PartnerEngagement.id,
            )
            .where(
                PartnerEngagement.partner_id == partner_id,
                PartnerEngagement.status == "active",
                PartnerEngagementProgram.program_id == program_id,
            )
        )
    ).all()
    ordered = sorted(engagements, key=lambda e: ENGAGEMENT_TYPES.index(e.engagement_type))
    return ordered[0] if ordered else None


async def _held_by_other(
    session: AsyncSession, org: Organization, partner: Partner, lead: Lead
) -> Lead | None:
    """A live lead of this person held by a different partner (then it's a claim)."""
    matches, _ = (
        await _matches(session, org.id, lead.phone_e164 or "", (lead.email or "").lower())
        if lead.phone_e164 or lead.email
        else ([], [])
    )
    months, now = protection_months(org), _now()
    for candidate in [lead, *matches]:
        if (
            candidate.partner_id is not None
            and candidate.partner_id != partner.id
            and candidate.deleted_at is None
            and protected_until(candidate, months) > now
        ):
            return candidate
    return None


def _registration(
    lead: Lead,
    partner: Partner,
    engagement: PartnerEngagement,
    program_id: uuid.UUID,
    now: datetime,
    *,
    outcome: str,
    matched: Lead | None = None,
) -> PartnerClientRegistration:
    return PartnerClientRegistration(
        organization_id=lead.organization_id,
        partner_id=partner.id,
        engagement_id=engagement.id,
        program_id=program_id,
        lead_id=lead.id if outcome == "attributed" else None,
        matched_lead_id=matched.id if matched else None,
        client_name=f"{lead.first_name} {lead.last_name or ''}".strip(),
        phone_e164=lead.phone_e164,
        email=lead.email,
        outcome=outcome,
        registered_at=now,
        declaration_at=now,
        via="referral_code",
        match_keys=[],
    )


async def _credit(
    session: AsyncSession,
    lead: Lead,
    partner: Partner,
    engagement: PartnerEngagement,
    program_id: uuid.UUID,
    *,
    actor_id: uuid.UUID | None,
    how: str,
    now: datetime,
) -> None:
    """Make the lead the partner's client and tell the partner."""
    previous = lead.partner_id
    lead.partner_id, lead.partner_engagement_id = partner.id, engagement.id
    lead.partner_registered_at = now
    lead.program_id = lead.program_id or program_id
    lead.referral_code = partner.referral_code
    lead.last_activity_at, lead.last_activity_note = now, "Credited by referral code"
    session.add(
        Activity(
            organization_id=lead.organization_id,
            lead_id=lead.id,
            user_id=actor_id,
            type="partner_registered",
            occurred_at=now,
            notes=(
                f"Credited to partner {partner.code} {partner.legal_name or ''} by referral "
                f"code {partner.referral_code} ({how})"
            ),
            meta={
                "partner_id": str(partner.id),
                "partner_code": partner.code,
                "referral_code": partner.referral_code,
                "engagement": engagement.engagement_type,
                "from_partner": str(previous) if previous else None,
            },
        )
    )
    session.add(_registration(lead, partner, engagement, program_id, now, outcome="attributed"))
    from app.services.b2b_service import login_email

    to = await login_email(session, partner.id)
    program = await session.get(Program, program_id)
    if to:
        await partner_email.send(
            session,
            organization_id=partner.organization_id,
            to=to,
            template="partner_referral_credited",
            subject="A client quoted your referral code",
            paragraphs=[
                f"{lead.first_name} {lead.last_name or ''}".strip()
                + f" contacted TEG directly and quoted your referral code "
                f"{partner.referral_code}" + (f" ({program.name})." if program else "."),
                "We have added them to your clients. You can follow the case in the Partner "
                "Portal.",
            ],
            link=("Open the Partner Portal", partner_email.web_link("/partner")),
        )


def _claim(
    session: AsyncSession,
    lead: Lead,
    partner: Partner,
    engagement: PartnerEngagement,
    program_id: uuid.UUID,
    held: Lead,
    now: datetime,
) -> None:
    """Another partner holds the client: a claim for Duplicate Claims."""
    registration = _registration(
        lead, partner, engagement, program_id, now, outcome="duplicate_partner", matched=held
    )
    registration.match_keys = ["referral code"]
    session.add(registration)


# --- Staff ---------------------------------------------------------------------------------


async def lookup(session: AsyncSession, current: CurrentUser, code: str) -> dict[str, Any]:
    """Who a code belongs to, and the programmes it can be used for."""
    partner = await partner_by_code(session, current.organization_id, code)
    if partner is None:
        raise not_found("Referral code")
    return {
        "partner_id": partner.id,
        "referral_code": partner.referral_code,
        "partner_code": partner.code,
        "partner_name": partner.legal_name,
        "programmes": [
            {"id": p.id, "name": p.name} for p in await _programmes(session, partner.id)
        ],
    }


async def apply_to_lead(
    session: AsyncSession,
    request: Request,
    current: CurrentUser,
    lead_id: uuid.UUID,
    code: str,
    program_id: uuid.UUID | None,
) -> dict[str, Any]:
    """A client who contacted TEG directly quoted a referral code: credit the partner."""
    lead = await lead_service.get_lead(session, current, lead_id)
    org = await session.get(Organization, current.organization_id)
    assert org is not None
    partner = await partner_by_code(session, org.id, code)
    if partner is None:
        raise invalid("unknown_code", "No active partner has that referral code.")
    if lead.partner_id == partner.id:
        raise conflict("already_credited", "This client is already credited to that partner.")
    program_id = program_id or lead.program_id
    if program_id is None:
        raise invalid("programme_required", "Choose the programme the client is interested in.")
    engagement = await _engagement_for(session, partner.id, program_id)
    if engagement is None:
        raise invalid(
            "programme_not_in_agreement",
            f"{partner.legal_name or partner.code}'s agreement doesn't cover this programme. "
            "Choose one of their programmes, or add it to their agreement first.",
        )
    now = _now()
    held = await _held_by_other(session, org, partner, lead)
    lead.referral_code = partner.referral_code
    if held is not None:
        _claim(session, lead, partner, engagement, program_id, held, now)
        outcome = "claim"
    else:
        await _credit(
            session,
            lead,
            partner,
            engagement,
            program_id,
            actor_id=current.user.id,
            how=f"entered by {current.user.full_name}",
            now=now,
        )
        if lead.owner_user_id and not await lead_service._works_partner_leads(  # noqa: SLF001
            session, lead.owner_user_id
        ):
            # The owner can't see partner clients: back to the Partnerships queue.
            await lead_service._assign(session, current, lead, None, "manual")  # noqa: SLF001
        outcome = "credited"
    add_audit_log(
        session,
        organization_id=org.id,
        actor_user_id=current.user.id,
        entity_type="lead",
        entity_id=lead.id,
        action="referral_code_applied",
        changes={"referral_code": [None, partner.referral_code], "outcome": [None, outcome]},
        request=request,
    )
    await session.commit()
    return {
        "outcome": outcome,
        "partner_name": partner.legal_name,
        "referral_code": partner.referral_code,
    }


async def set_code(
    session: AsyncSession, request: Request, current: CurrentUser, partner_id: uuid.UUID, code: str
) -> str:
    """A Super Admin changes a partner's referral code."""
    if not current.is_super_admin:
        raise forbidden("Only a Super Admin can change a referral code.")
    partner = await session.get(Partner, partner_id)
    if partner is None or partner.organization_id != current.organization_id:
        raise not_found("Partner")
    cleaned = normalise(code)
    if not cleaned or not CODE_SHAPE.match(cleaned):
        raise invalid("invalid_code", "Use 3 to 12 letters and digits, e.g. ABC01.")
    taken = await session.scalar(
        select(Partner.id).where(
            Partner.organization_id == partner.organization_id,
            func.upper(Partner.referral_code) == cleaned,
            Partner.id != partner.id,
        )
    )
    if taken:
        raise conflict("code_taken", "Another partner already has that referral code.")
    before = partner.referral_code
    partner.referral_code = cleaned
    add_audit_log(
        session,
        organization_id=partner.organization_id,
        actor_user_id=current.user.id,
        entity_type="partner",
        entity_id=partner.id,
        action="referral_code_changed",
        changes={"referral_code": [before, cleaned]},
        request=request,
    )
    await session.commit()
    return cleaned


# --- Intake (website, Meta, imports) ---------------------------------------------------------


def code_from_answers(answers: dict[str, Any]) -> str | None:
    """The answer to a "Referral code" question, if the form has one."""
    for key, value in answers.items():
        if "referral" in key.lower() and isinstance(value, str | int) and str(value).strip():
            return str(value).strip()[:40]
    return None


@dataclass
class IntakeReferral:
    """What to do with a referral code that came in on a form."""

    code: str
    partner: Partner | None = None
    engagement: PartnerEngagement | None = None
    program_id: uuid.UUID | None = None
    held: Lead | None = None
    problem: str | None = None

    @property
    def credits(self) -> bool:
        """The new lead goes straight to the partner (no round-robin)."""
        return self.engagement is not None and self.held is None

    @classmethod
    async def decide(
        cls, session: AsyncSession, org: Organization, code: str, lead: Lead
    ) -> "IntakeReferral":
        """Check the code before the lead is routed."""
        decision = cls(code=code)
        partner = await partner_by_code(session, org.id, code)
        if partner is None:
            decision.problem = f"The client quoted referral code {code}, which matches no partner."
            return decision
        decision.partner = partner
        decision.program_id = lead.program_id
        decision.engagement = await _engagement_for(session, partner.id, lead.program_id)
        if decision.engagement is None:
            decision.problem = (
                f"The client quoted referral code {partner.referral_code} "
                f"({partner.legal_name or partner.code}), but that partner's agreement doesn't "
                "cover this programme. Apply the code from the lead once the programme is set."
            )
            return decision
        decision.held = await _held_by_other(session, org, partner, lead)
        return decision

    async def finish(self, session: AsyncSession, lead: Lead, now: datetime) -> None:
        """After the lead is saved: credit, claim or leave a note for staff."""
        lead.referral_code = normalise(self.code)
        if self.problem or self.partner is None or self.engagement is None:
            session.add(
                Activity(
                    organization_id=lead.organization_id,
                    lead_id=lead.id,
                    user_id=None,
                    type="comment",
                    occurred_at=now,
                    notes=self.problem,
                )
            )
            return
        assert self.program_id is not None
        if self.held is not None:
            _claim(session, lead, self.partner, self.engagement, self.program_id, self.held, now)
            return
        await _credit(
            session,
            lead,
            self.partner,
            self.engagement,
            self.program_id,
            actor_id=None,
            how="quoted on the form",
            now=now,
        )
