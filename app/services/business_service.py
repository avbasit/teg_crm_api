"""Business Formation, phase 1: company records on a client's lead.

A company sits on the client's lead; a client can have several. The lead must be on a
programme flagged "Business formation" (Settings › Customizations). Who can see a company
follows who can see its lead; the ``business_formation`` menu rights decide what they
can do with it. Reminders (renewal, CT, VAT) come in phase 2.
"""

import uuid
from dataclasses import dataclass
from datetime import date
from typing import Any, Literal
from zoneinfo import ZoneInfo

from fastapi import Request
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.dates import add_months, next_quarterly
from app.core.errors import invalid, not_found
from app.core.phone import normalise_phone
from app.core.viewer_time import timezone_for
from app.models.business import BusinessEntity, ComplianceEvent
from app.models.configuration import Program
from app.models.leads import Activity, Lead
from app.repositories.audit_repository import add_audit_log, diff
from app.schemas.business import (
    BusinessEntityCreate,
    BusinessEntityOut,
    BusinessEntityUpdate,
    ClosedCycleOut,
    CompanyWithClient,
    CycleOut,
    LeadRef,
    NextDue,
)
from app.schemas.users import UserRef
from app.services import compliance_service, processing_renewals
from app.services.access import CurrentUser
from app.services.intake_service import now_utc
from app.services.lead_service import get_lead, lead_scope, scoped

DUE_SOON_DAYS = 30
_AUDITED = [
    "client_name", "company_name", "phone_e164", "email", "residential_address", "country",
    "city", "jurisdiction_type", "jurisdiction_name", "registration_date", "renewal_date",
    "ct_registered_by_teg", "vat_registered_by_teg", "ct_filing_date", "vat_first_filing_date",
    "remarks",
]  # fmt: skip


def today_for(current: CurrentUser) -> date:  # noqa: ARG001 - kept for org-aware callers
    """Today on the user's own calendar (their computer's timezone)."""
    return now_utc().astimezone(ZoneInfo(timezone_for(None))).date()


def _next(entity: BusinessEntity, today: date) -> tuple[date | None, NextDue | None]:
    """The next VAT quarter, and the nearest of renewal / CT / VAT (none once liquidated)."""
    next_vat = (
        next_quarterly(entity.vat_first_filing_date, today)
        if entity.vat_first_filing_date
        else None
    )
    if entity.status != "active":
        return next_vat, None
    due: list[tuple[date, Literal["renewal", "ct_filing", "vat_filing"]]] = [
        (entity.renewal_date, "renewal")
    ]
    if entity.ct_filing_date:
        due.append((entity.ct_filing_date, "ct_filing"))
    if next_vat:
        due.append((next_vat, "vat_filing"))
    day, obligation = min(due)
    return next_vat, NextDue(obligation=obligation, due_date=day, days_left=(day - today).days)


def to_out(
    entity: BusinessEntity,
    today: date,
    cycles: list[ComplianceEvent] | None = None,
    can_act: bool | None = None,
    *,
    can_skip: bool | None = None,
    can_reopen: bool | None = None,
    closed: list[ComplianceEvent] | None = None,
) -> BusinessEntityOut:
    """API view of a company record (open cycles drive the next due date when known)."""
    next_vat, next_due = _next(entity, today)
    open_cycles = [
        CycleOut(id=c.id, obligation=c.kind, due_date=c.due_date,  # type: ignore[arg-type]
                 days_left=(c.due_date - today).days)
        for c in cycles or []
    ]  # fmt: skip
    if open_cycles and entity.status == "active":
        first = min(open_cycles, key=lambda c: c.due_date)
        next_due = NextDue(
            obligation=first.obligation, due_date=first.due_date, days_left=first.days_left
        )
        vat = next((c for c in open_cycles if c.obligation == "vat_filing"), None)
        next_vat = vat.due_date if vat else next_vat
    lead = entity.lead
    return BusinessEntityOut(
        id=entity.id,
        lead=LeadRef(
            id=lead.id,
            full_name=lead.full_name,
            owner=UserRef.model_validate(lead.owner) if lead.owner else None,
        ),
        client_name=entity.client_name,
        company_name=entity.company_name,
        phone=entity.phone_e164,
        email=entity.email,
        residential_address=entity.residential_address,
        country=entity.country,
        city=entity.city,
        jurisdiction_type=entity.jurisdiction_type,  # type: ignore[arg-type]
        jurisdiction_name=entity.jurisdiction_name,
        registration_date=entity.registration_date,
        renewal_date=entity.renewal_date,
        ct_registered_by_teg=entity.ct_registered_by_teg,
        vat_registered_by_teg=entity.vat_registered_by_teg,
        ct_filing_date=entity.ct_filing_date,
        vat_first_filing_date=entity.vat_first_filing_date,
        next_vat_date=next_vat,
        next_due=next_due,
        open_cycles=open_cycles,
        can_act=can_act,
        can_skip=can_skip,
        can_reopen=can_reopen,
        recent_cycles=[
            ClosedCycleOut(
                id=c.id,
                obligation=c.kind,
                due_date=c.due_date,  # type: ignore[arg-type]
                status=c.status,
                outcome=c.outcome,  # type: ignore[arg-type]
                skip_reason=c.skip_reason,
                closed_at=c.closed_at,
            )
            for c in closed or []
        ],  # fmt: skip
        status=entity.status,  # type: ignore[arg-type]
        liquidated_at=entity.liquidated_at,
        remarks=entity.remarks,
        created_at=entity.created_at,
        updated_at=entity.updated_at,
    )


def _phone(value: str | None) -> str | None:
    if not value:
        return None
    phone = normalise_phone(value)
    if phone is None or phone.e164 is None:
        raise invalid("invalid_phone", "Enter the contact number with its country code, e.g. +44…")
    return phone.e164


def _check_dates(entity: BusinessEntity) -> None:
    if entity.renewal_date <= entity.registration_date:
        raise invalid("renewal_before_registration", "The renewal date must be after registration.")


def _audit(
    session: AsyncSession,
    request: Request,
    current: CurrentUser,
    entity: BusinessEntity,
    action: str,
    changes: dict[str, Any],
) -> None:
    add_audit_log(
        session,
        organization_id=current.organization_id,
        actor_user_id=current.user.id,
        entity_type="business_entity",
        entity_id=entity.id,
        action=action,
        changes=changes,
        request=request,
    )


def _timeline(session: AsyncSession, current: CurrentUser, lead: Lead, change: list[Any]) -> None:
    session.add(
        Activity(
            organization_id=lead.organization_id,
            lead_id=lead.id,
            user_id=current.user.id,
            type="edit",
            occurred_at=now_utc(),
            meta={"changes": {"company": change}},
        )
    )


async def _entity(
    session: AsyncSession, current: CurrentUser, entity_id: uuid.UUID
) -> BusinessEntity:
    entity = await session.get(BusinessEntity, entity_id, populate_existing=True)
    if (
        entity is None
        or entity.organization_id != current.organization_id
        or entity.deleted_at is not None
    ):
        raise not_found("Company")
    await get_lead(session, current, entity.lead_id)  # 404 unless the lead is in your scope
    return entity


async def list_for_lead(
    session: AsyncSession, current: CurrentUser, lead_id: uuid.UUID
) -> list[BusinessEntityOut]:
    """The lead's companies, newest registration first."""
    await get_lead(session, current, lead_id)
    rows = await session.scalars(
        select(BusinessEntity)
        .where(BusinessEntity.lead_id == lead_id, BusinessEntity.deleted_at.is_(None))
        .order_by(BusinessEntity.registration_date.desc(), BusinessEntity.created_at.desc())
    )
    today = today_for(current)
    entities = list(rows.unique())
    cycles = await compliance_service.open_events(session, [e.id for e in entities])
    lead = await get_lead(session, current, lead_id)
    allowed = await compliance_service.can_act(session, current, lead)
    skipper = await compliance_service.can_skip(session, current, lead)
    closed = await compliance_service.closed_events(session, [e.id for e in entities])
    reopen = compliance_service.is_super_admin(current)
    visas = await processing_renewals.visa_files(session, [e.id for e in entities])
    out = [
        to_out(e, today, cycles.get(e.id, []), allowed, can_skip=skipper, can_reopen=reopen,
               closed=closed.get(e.id, []))
        for e in entities
    ]  # fmt: skip
    for item in out:
        item.visa_files = visas.get(item.id, [])
    return out


async def create(
    session: AsyncSession,
    request: Request,
    current: CurrentUser,
    lead_id: uuid.UUID,
    data: BusinessEntityCreate,
) -> BusinessEntityOut:
    """Add a company to a lead on a Business Formation programme."""
    lead = await get_lead(session, current, lead_id)
    if lead.program is None or not lead.program.is_business_formation:
        raise invalid(
            "not_business_formation",
            "Set the lead's programme to a Business Formation programme first.",
        )
    entity = BusinessEntity(
        organization_id=current.organization_id,
        lead_id=lead.id,
        contact_id=lead.contact_id,
        client_name=(data.client_name or lead.full_name).strip(),
        company_name=data.company_name.strip(),
        phone_e164=_phone(data.phone) if data.phone else (lead.phone_e164 or None),
        email=(data.email or lead.email or None),
        residential_address=data.residential_address,
        country=data.country,
        city=data.city.strip(),
        jurisdiction_type=data.jurisdiction_type,
        jurisdiction_name=data.jurisdiction_name.strip(),
        registration_date=data.registration_date,
        renewal_date=data.renewal_date or add_months(data.registration_date, 12),
        ct_registered_by_teg=data.ct_registered_by_teg,
        vat_registered_by_teg=data.vat_registered_by_teg,
        ct_filing_date=data.ct_filing_date,
        vat_first_filing_date=data.vat_first_filing_date,
        remarks=data.remarks,
        status="active",
        created_by_user_id=current.user.id,
    )
    if entity.email:
        entity.email = entity.email.lower()
    _check_dates(entity)
    session.add(entity)
    await session.flush()
    _audit(session, request, current, entity, "create",
           diff({}, {f: getattr(entity, f) for f in _AUDITED}))  # fmt: skip
    _timeline(session, current, lead, [None, entity.company_name])
    await compliance_service.after_change(session, entity)
    await session.commit()
    return await one(session, current, entity.id)


async def update(
    session: AsyncSession,
    request: Request,
    current: CurrentUser,
    entity_id: uuid.UUID,
    data: BusinessEntityUpdate,
) -> BusinessEntityOut:
    """Edit a company record (dates included; phase 2 reschedules reminders from them)."""
    entity = await _entity(session, current, entity_id)
    before = {f: getattr(entity, f) for f in _AUDITED}
    required = {"client_name", "company_name", "country", "city", "jurisdiction_type",
                "jurisdiction_name", "registration_date", "renewal_date",
                "ct_registered_by_teg", "vat_registered_by_teg"}  # fmt: skip
    for field, value in data.model_dump(exclude_unset=True).items():
        if field in required and value is None:
            raise invalid("required", f"{field.replace('_', ' ').capitalize()} can't be empty.")
        if field == "phone":
            entity.phone_e164 = _phone(value)
        elif field == "email":
            entity.email = value.lower() if value else None
        else:
            setattr(entity, field, value.strip() if isinstance(value, str) else value)
    _check_dates(entity)
    changes = diff(before, {f: getattr(entity, f) for f in _AUDITED})
    if changes:
        _audit(session, request, current, entity, "update", changes)
        kinds = tuple(
            kind for kind, field in (("renewal", "renewal_date"), ("ct_filing", "ct_filing_date"),
                                     ("vat_filing", "vat_first_filing_date"))
            if field in changes
        )  # fmt: skip
        if kinds:  # a changed date reschedules that obligation's reminders
            await compliance_service.after_change(session, entity, kinds)
        await session.commit()
    return await one(session, current, entity.id)


async def one(
    session: AsyncSession, current: CurrentUser, entity_id: uuid.UUID
) -> BusinessEntityOut:
    """One company with its open cycles and whether you may act on them."""
    entity = await _entity(session, current, entity_id)
    cycles = await compliance_service.open_events(session, [entity.id])
    allowed = await compliance_service.can_act(session, current, entity.lead)
    skipper = await compliance_service.can_skip(session, current, entity.lead)
    closed = await compliance_service.closed_events(session, [entity.id])
    out = to_out(
        entity, today_for(current), cycles.get(entity.id, []), allowed, can_skip=skipper,
        can_reopen=compliance_service.is_super_admin(current), closed=closed.get(entity.id, []),
    )  # fmt: skip
    out.visa_files = (await processing_renewals.visa_files(session, [entity.id])).get(entity.id, [])
    return out


async def delete(
    session: AsyncSession, request: Request, current: CurrentUser, entity_id: uuid.UUID
) -> None:
    """Remove a company entered by mistake (kept for the audit log)."""
    entity = await _entity(session, current, entity_id)
    entity.deleted_at = now_utc()
    for cycles in (await compliance_service.open_events(session, [entity.id])).values():
        for cycle in cycles:
            await compliance_service.close_cycle(session, cycle, "cancelled", current.user.id)
    _audit(
        session, request, current, entity, "delete", {"company_name": [entity.company_name, None]}
    )
    _timeline(session, current, entity.lead, [entity.company_name, None])
    await session.commit()


@dataclass
class ListFilters:
    """Business Formation list filters."""

    status: Literal["active", "liquidated"] | None = None
    due: Literal["due_soon", "overdue"] | None = None
    obligation: Literal["renewal", "ct_filing", "vat_filing"] | None = None
    search: str | None = None
    limit: int = 50
    offset: int = 0


def _obligation_date(item: BusinessEntityOut, obligation: str | None) -> date | None:
    if obligation == "renewal":
        return item.renewal_date
    if obligation == "ct_filing":
        return item.ct_filing_date
    if obligation == "vat_filing":
        return item.next_vat_date
    return item.next_due.due_date if item.next_due else None


async def list_all(
    session: AsyncSession, current: CurrentUser, filters: ListFilters
) -> tuple[int, list[BusinessEntityOut]]:
    """Every company the user can see, soonest due first."""
    owners = await lead_scope(session, current)
    query = scoped(
        select(BusinessEntity).join(Lead, Lead.id == BusinessEntity.lead_id), current, owners
    ).where(BusinessEntity.deleted_at.is_(None))
    if filters.status:
        query = query.where(BusinessEntity.status == filters.status)
    if filters.search:
        term = f"%{filters.search.strip()}%"
        query = query.where(
            or_(
                BusinessEntity.company_name.ilike(term),
                BusinessEntity.client_name.ilike(term),
                func.coalesce(BusinessEntity.jurisdiction_name, "").ilike(term),
            )
        )
    today = today_for(current)
    entities = list((await session.scalars(query)).unique())
    cycles = await compliance_service.open_events(session, [e.id for e in entities])
    items = [to_out(e, today, cycles.get(e.id, [])) for e in entities]
    if filters.due or filters.obligation:
        kept = []
        for item in items:
            if item.status != "active":
                continue
            day = _obligation_date(item, filters.obligation)
            if day is None:
                continue
            days = (day - today).days
            if filters.due == "overdue" and days >= 0:
                continue
            if filters.due == "due_soon" and not 0 <= days <= DUE_SOON_DAYS:
                continue
            kept.append(item)
        items = kept
    items.sort(key=lambda i: (i.next_due is None, i.next_due.due_date if i.next_due else date.max,
                              i.company_name.lower()))  # fmt: skip
    return len(items), items[filters.offset : filters.offset + filters.limit]


async def formation_programme(session: AsyncSession, current: CurrentUser) -> Program:
    """The programme new Business Formation clients get ("Business Formation" if flagged)."""
    programmes = list(
        await session.scalars(
            select(Program)
            .where(
                Program.organization_id == current.organization_id,
                Program.is_business_formation.is_(True),
                Program.is_active.is_(True),
            )
            .order_by(Program.name)
        )
    )
    if not programmes:
        raise invalid(
            "no_formation_programme",
            "Flag a programme as Business formation in Settings › Customizations first.",
        )
    return next((p for p in programmes if p.name == "Business Formation"), programmes[0])


async def create_with_client(
    session: AsyncSession, request: Request, current: CurrentUser, data: CompanyWithClient
) -> BusinessEntityOut:
    """Business Formation page › Add company: for an existing lead or a new client."""
    from app.schemas.leads import LeadCreate, LeadUpdate  # noqa: PLC0415
    from app.services import lead_service  # noqa: PLC0415

    # Check the company before touching any lead, so a mistake leaves nothing behind.
    renewal = data.renewal_date or add_months(data.registration_date, 12)
    if renewal <= data.registration_date:
        raise invalid("renewal_before_registration", "The renewal date must be after registration.")
    if data.phone:
        _phone(data.phone)
    programme = await formation_programme(session, current)

    if data.new_client is not None:
        client = data.new_client
        lead = await lead_service.create_lead(
            session,
            request,
            current,
            LeadCreate(first_name=client.first_name, last_name=client.last_name,
                       phone=client.phone, email=client.email),
        )  # fmt: skip
        lead_id = lead.id
    else:
        assert data.lead_id is not None
        lead_id = (await get_lead(session, current, data.lead_id)).id
    lead = await get_lead(session, current, lead_id)
    if lead.program is None or not lead.program.is_business_formation:
        await lead_service.update_lead(
            session, request, current, lead.id, LeadUpdate(program_id=programme.id)
        )
    company = BusinessEntityCreate.model_validate(
        data.model_dump(exclude={"lead_id", "new_client"})
    )
    return await create(session, request, current, lead.id, company)
