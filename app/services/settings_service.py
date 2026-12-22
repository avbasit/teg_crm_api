"""Organisation profile, customizations (statuses, labels, markets, programmes), duplicate rules."""

import uuid
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import Request
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import conflict, forbidden, invalid, not_found
from app.models.configuration import (
    Label,
    LeadStatus,
    Market,
    Program,
    ProgramRoute,
    StaffLocation,
)
from app.models.identity import User
from app.models.organization import Organization
from app.repositories.audit_repository import add_audit_log, diff
from app.schemas.settings import (
    DuplicateRules,
    DuplicateRulesUpdate,
    LabelIn,
    LeadStatusCreate,
    LeadStatusUpdate,
    MarketCreate,
    MarketUpdate,
    OrganizationRules,
    OrganizationRulesUpdate,
    OrganizationUpdate,
    ProgramCreate,
    ProgramRouteCreate,
    ProgramRouteUpdate,
    ProgramUpdate,
    StaffLocationCreate,
    StaffLocationUpdate,
)
from app.services import partner_marketing_service
from app.services.access import CurrentUser
from app.services.intake_service import read_duplicate_rules, write_duplicate_rules


async def _flush(session: AsyncSession, duplicate_message: str) -> None:
    """Flush to get server-generated ids, turning a unique-constraint hit into 409."""
    try:
        await session.flush()
    except IntegrityError as exc:
        await session.rollback()
        raise conflict("duplicate", duplicate_message) from exc


def _fields(entity: object, names: list[str]) -> dict[str, Any]:
    return {name: getattr(entity, name) for name in names}


def _check_timezone(name: str) -> str:
    """An IANA time zone name, or a 422 explaining the expected form."""
    try:
        ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise invalid("invalid_timezone", "Unknown timezone. Use a name like Asia/Dubai.") from exc
    return name


async def _save(
    session: AsyncSession,
    request: Request,
    current: CurrentUser,
    *,
    entity_type: str,
    entity_id: uuid.UUID,
    action: str,
    changes: dict[str, Any],
    duplicate_message: str,
) -> None:
    if not changes:
        return
    add_audit_log(
        session,
        organization_id=current.organization_id,
        actor_user_id=current.user.id,
        entity_type=entity_type,
        entity_id=entity_id,
        action=action,
        changes=changes,
        request=request,
    )
    try:
        await session.commit()
    except IntegrityError as exc:
        await session.rollback()
        raise conflict("duplicate", duplicate_message) from exc


# --- Organisation -------------------------------------------------------------------


async def get_organization(session: AsyncSession, current: CurrentUser) -> Organization:
    """The caller's organisation."""
    org = await session.get(Organization, current.organization_id)
    if org is None:
        raise not_found("Organisation")
    return org


async def update_organization(
    session: AsyncSession, request: Request, current: CurrentUser, data: OrganizationUpdate
) -> Organization:
    """Edit the organisation profile."""
    org = await get_organization(session, current)
    names = ["name", "logo_url", "phone", "timezone", "default_currency"]
    before = _fields(org, names)
    updates = data.model_dump(exclude_unset=True)
    if updates.get("timezone"):
        _check_timezone(updates["timezone"])
    for field, value in updates.items():
        if field in ("name", "timezone", "default_currency") and value is None:
            raise invalid("required", f"{field.replace('_', ' ').capitalize()} can't be empty.")
        setattr(org, field, value)
    await _save(
        session,
        request,
        current,
        entity_type="organization",
        entity_id=org.id,
        action="update",
        changes=diff(before, _fields(org, names)),
        duplicate_message="Conflicting organisation details.",
    )
    await session.refresh(org)
    return org


# --- Organisation rules (settings JSON) -------------------------------------------------

_RULE_RIGHTS = {
    "hide_history_on_reassign": "settings.roles",
    "deal_value": "settings.customizations",
    "mql_status_references": "settings.customizations",
}


def read_rules(org: Organization) -> OrganizationRules:
    """Rules from ``organizations.settings``, with defaults for anything unset."""
    stored = org.settings or {}
    return OrganizationRules.model_validate(
        {key: stored[key] for key in OrganizationRules.model_fields if key in stored}
    )


async def update_rules(
    session: AsyncSession, request: Request, current: CurrentUser, data: OrganizationRulesUpdate
) -> OrganizationRules:
    """Change organisation-wide switches; each needs edit rights on its own screen."""
    org = await get_organization(session, current)
    updates = data.model_dump(exclude_unset=True, exclude_none=True)
    for key in updates:
        if not current.can(_RULE_RIGHTS[key], "edit"):
            raise forbidden()
    if "mql_status_references" in updates:
        known = {s.reference for s in await list_statuses(session, current)}
        unknown = set(updates["mql_status_references"]) - known
        if unknown:
            raise invalid("unknown_status", f"Unknown status: {', '.join(sorted(unknown))}.")

    before = read_rules(org).model_dump()
    settings = dict(org.settings or {})
    settings.update(updates)
    org.settings = settings  # reassign so SQLAlchemy sees the JSON change
    after = read_rules(org).model_dump()
    await _save(
        session,
        request,
        current,
        entity_type="organization",
        entity_id=org.id,
        action="rules_update",
        changes=diff(before, after),
        duplicate_message="Couldn't save the settings.",
    )
    return read_rules(org)


# --- Lead statuses ------------------------------------------------------------------

_STATUS_FIELDS = ["name", "color", "is_contacted", "is_mql", "is_won", "is_terminal", "is_active"]


async def list_statuses(session: AsyncSession, current: CurrentUser) -> list[LeadStatus]:
    """Statuses in pipeline order (inactive ones included, flagged)."""
    return list(
        await session.scalars(
            select(LeadStatus)
            .where(LeadStatus.organization_id == current.organization_id)
            .order_by(LeadStatus.sort_order)
        )
    )


async def _get_status(
    session: AsyncSession, current: CurrentUser, status_id: uuid.UUID
) -> LeadStatus:
    status = await session.get(LeadStatus, status_id)
    if status is None or status.organization_id != current.organization_id:
        raise not_found("Status")
    return status


async def create_status(
    session: AsyncSession, request: Request, current: CurrentUser, data: LeadStatusCreate
) -> LeadStatus:
    """Add a custom status at the end of the pipeline."""
    last = await session.scalar(
        select(func.max(LeadStatus.sort_order)).where(
            LeadStatus.organization_id == current.organization_id
        )
    )
    status = LeadStatus(
        organization_id=current.organization_id,
        sort_order=(last or 0) + 1,
        is_system=False,
        **data.model_dump(),
    )
    session.add(status)
    await _flush(session, "A status with that reference or name already exists.")
    await _save(
        session,
        request,
        current,
        entity_type="lead_status",
        entity_id=status.id,
        action="create",
        changes=diff({}, data.model_dump()),
        duplicate_message="A status with that reference already exists.",
    )
    return status


async def update_status(
    session: AsyncSession,
    request: Request,
    current: CurrentUser,
    status_id: uuid.UUID,
    data: LeadStatusUpdate,
) -> LeadStatus:
    """Rename, recolour or change the flags of a status."""
    status = await _get_status(session, current, status_id)
    before = _fields(status, _STATUS_FIELDS)
    for field, value in data.model_dump(exclude_unset=True).items():
        if value is None:
            raise invalid("required", f"{field} can't be empty.")
        if status.is_system and field == "is_active" and value is False:
            raise conflict("system_status", "Built-in statuses can't be deactivated.")
        setattr(status, field, value)
    await _save(
        session,
        request,
        current,
        entity_type="lead_status",
        entity_id=status.id,
        action="update",
        changes=diff(before, _fields(status, _STATUS_FIELDS)),
        duplicate_message="A status with that name already exists.",
    )
    return status


async def reorder_statuses(
    session: AsyncSession, request: Request, current: CurrentUser, ids: list[uuid.UUID]
) -> list[LeadStatus]:
    """Set the pipeline order (drag-to-reorder). Every status id must be included once."""
    statuses = await list_statuses(session, current)
    if sorted(ids) != sorted(s.id for s in statuses):
        raise invalid("incomplete_order", "Send every status exactly once.")
    before = [s.reference for s in statuses]
    by_id = {s.id: s for s in statuses}
    for position, status_id in enumerate(ids, start=1):
        by_id[status_id].sort_order = position
    after = [by_id[i].reference for i in ids]
    await _save(
        session,
        request,
        current,
        entity_type="lead_status",
        entity_id="order",
        action="reorder",
        changes={"order": [before, after]} if before != after else {},
        duplicate_message="Couldn't save the new order.",
    )
    return await list_statuses(session, current)


# --- Labels -------------------------------------------------------------------------


async def list_labels(session: AsyncSession, current: CurrentUser) -> list[Label]:
    """Labels, alphabetical."""
    return list(
        await session.scalars(
            select(Label)
            .where(Label.organization_id == current.organization_id)
            .order_by(Label.name)
        )
    )


async def _get_label(session: AsyncSession, current: CurrentUser, label_id: uuid.UUID) -> Label:
    label = await session.get(Label, label_id)
    if label is None or label.organization_id != current.organization_id:
        raise not_found("Label")
    return label


async def save_label(
    session: AsyncSession,
    request: Request,
    current: CurrentUser,
    data: LabelIn,
    label_id: uuid.UUID | None = None,
) -> Label:
    """Create a label, or update one when ``label_id`` is given."""
    if label_id is None:
        label = Label(
            organization_id=current.organization_id, name=data.name.strip(), color=data.color
        )
        session.add(label)
        await _flush(session, "A label with that name already exists.")
        before: dict[str, Any] = {}
        action = "create"
    else:
        label = await _get_label(session, current, label_id)
        before = _fields(label, ["name", "color"])
        label.name, label.color, action = data.name.strip(), data.color, "update"
    await _save(
        session,
        request,
        current,
        entity_type="label",
        entity_id=label.id,
        action=action,
        changes=diff(before, _fields(label, ["name", "color"])),
        duplicate_message="A label with that name already exists.",
    )
    return label


async def delete_label(
    session: AsyncSession, request: Request, current: CurrentUser, label_id: uuid.UUID
) -> None:
    """Delete a label (it is removed from every lead)."""
    label = await _get_label(session, current, label_id)
    changes = diff(_fields(label, ["name", "color"]), {"name": None, "color": None})
    await session.delete(label)
    await _save(
        session,
        request,
        current,
        entity_type="label",
        entity_id=label.id,
        action="delete",
        changes=changes,
        duplicate_message="Couldn't delete the label.",
    )


# --- Markets ------------------------------------------------------------------------

_MARKET_FIELDS = ["name", "is_active"]


async def list_markets(session: AsyncSession, current: CurrentUser) -> list[Market]:
    """Markets in their display order."""
    return list(
        await session.scalars(
            select(Market)
            .where(Market.organization_id == current.organization_id)
            .order_by(Market.sort_order, Market.name)
        )
    )


async def create_market(
    session: AsyncSession, request: Request, current: CurrentUser, data: MarketCreate
) -> Market:
    """Add a market at the end of the list."""
    last = await session.scalar(
        select(func.max(Market.sort_order)).where(Market.organization_id == current.organization_id)
    )
    market = Market(
        organization_id=current.organization_id, name=data.name.strip(), sort_order=(last or 0) + 1
    )
    session.add(market)
    await _flush(session, "A market with that name already exists.")
    await _save(
        session,
        request,
        current,
        entity_type="market",
        entity_id=market.id,
        action="create",
        changes=diff({}, {"name": market.name}),
        duplicate_message="A market with that name already exists.",
    )
    return market


async def update_market(
    session: AsyncSession,
    request: Request,
    current: CurrentUser,
    market_id: uuid.UUID,
    data: MarketUpdate,
) -> Market:
    """Rename or (de)activate a market."""
    market = await session.get(Market, market_id)
    if market is None or market.organization_id != current.organization_id:
        raise not_found("Market")
    before = _fields(market, _MARKET_FIELDS)
    for field, value in data.model_dump(exclude_unset=True).items():
        if value is None:
            raise invalid("required", f"{field} can't be empty.")
        setattr(market, field, value.strip() if isinstance(value, str) else value)
    await _save(
        session,
        request,
        current,
        entity_type="market",
        entity_id=market.id,
        action="update",
        changes=diff(before, _fields(market, _MARKET_FIELDS)),
        duplicate_message="A market with that name already exists.",
    )
    await session.refresh(market)
    return market


# --- Staff locations -------------------------------------------------------------

_LOCATION_FIELDS = ["name", "letter", "timezone", "is_active"]
_LOCATION_TAKEN = "A location with that name or letter already exists."


async def list_staff_locations(
    session: AsyncSession, current: CurrentUser
) -> list[tuple[StaffLocation, int]]:
    """Staff locations in display order, each with how many staff (not archived) are there."""
    counts = (
        select(User.staff_location_id, func.count().label("n"))
        .where(User.organization_id == current.organization_id, User.status != "archived")
        .group_by(User.staff_location_id)
        .subquery()
    )
    rows = await session.execute(
        select(StaffLocation, func.coalesce(counts.c.n, 0))
        .outerjoin(counts, counts.c.staff_location_id == StaffLocation.id)
        .where(StaffLocation.organization_id == current.organization_id)
        .order_by(StaffLocation.sort_order, StaffLocation.name)
    )
    return [(location, int(n)) for location, n in rows.all()]


async def create_staff_location(
    session: AsyncSession, request: Request, current: CurrentUser, data: StaffLocationCreate
) -> StaffLocation:
    """Add a location at the end of the list."""
    last = await session.scalar(
        select(func.max(StaffLocation.sort_order)).where(
            StaffLocation.organization_id == current.organization_id
        )
    )
    location = StaffLocation(
        organization_id=current.organization_id,
        name=data.name.strip(),
        letter=data.letter.upper(),
        timezone=_check_timezone(data.timezone.strip()),
        sort_order=(last or 0) + 1,
    )
    session.add(location)
    await _flush(session, _LOCATION_TAKEN)
    await _save(
        session,
        request,
        current,
        entity_type="staff_location",
        entity_id=location.id,
        action="create",
        changes=diff({}, _fields(location, _LOCATION_FIELDS)),
        duplicate_message=_LOCATION_TAKEN,
    )
    return location


async def update_staff_location(
    session: AsyncSession,
    request: Request,
    current: CurrentUser,
    location_id: uuid.UUID,
    data: StaffLocationUpdate,
) -> StaffLocation:
    """Rename, change the letter (new codes only) or (de)activate a location."""
    location = await session.get(StaffLocation, location_id)
    if location is None or location.organization_id != current.organization_id:
        raise not_found("Location")
    before = _fields(location, _LOCATION_FIELDS)
    for field, value in data.model_dump(exclude_unset=True).items():
        if value is None:
            raise invalid("required", f"{field} can't be empty.")
        if field == "letter":
            value = value.upper()
        if field == "timezone":
            value = _check_timezone(value.strip())
        setattr(location, field, value.strip() if isinstance(value, str) else value)
    await _save(
        session,
        request,
        current,
        entity_type="staff_location",
        entity_id=location.id,
        action="update",
        changes=diff(before, _fields(location, _LOCATION_FIELDS)),
        duplicate_message=_LOCATION_TAKEN,
    )
    await session.refresh(location)
    return location


# --- Duplicate rules ----------------------------------------------------------------


async def get_duplicate_rules(session: AsyncSession, current: CurrentUser) -> DuplicateRules:
    """Settings › Duplicate Rules."""
    return read_duplicate_rules(await get_organization(session, current))


async def update_duplicate_rules(
    session: AsyncSession, request: Request, current: CurrentUser, data: DuplicateRulesUpdate
) -> DuplicateRules:
    """Change how repeat enquiries are blocked and routed."""
    org = await get_organization(session, current)
    before = read_duplicate_rules(org)
    after = before.model_copy(update=data.model_dump(exclude_unset=True, exclude_none=True))
    write_duplicate_rules(org, after)
    await _save(
        session,
        request,
        current,
        entity_type="organization",
        entity_id=org.id,
        action="duplicate_rules_update",
        changes=diff(before.model_dump(), after.model_dump()),
        duplicate_message="Couldn't save the rules.",
    )
    return read_duplicate_rules(org)


# --- Programmes ---------------------------------------------------------------------

_PROGRAM_FIELDS = [
    "name", "country", "is_active", "is_business_formation", "offered_to_partners", "category",
    "agent_of_record_required", "min_passport_validity_months", "needs_company",
]  # fmt: skip
_PROGRAM_REQUIRED = (
    "name",
    "is_active",
    "is_business_formation",
    "offered_to_partners",
    "agent_of_record_required",
    "needs_company",
)


async def list_programs(session: AsyncSession, current: CurrentUser) -> list[Program]:
    """Programmes, alphabetical by name."""
    return list(
        await session.scalars(
            select(Program)
            .where(Program.organization_id == current.organization_id)
            .order_by(Program.name)
        )
    )


async def create_program(
    session: AsyncSession, request: Request, current: CurrentUser, data: ProgramCreate
) -> Program:
    """Add a programme."""
    program = Program(organization_id=current.organization_id, **data.model_dump())
    session.add(program)
    await _flush(session, "A programme with that code already exists.")
    await _save(
        session,
        request,
        current,
        entity_type="program",
        entity_id=program.id,
        action="create",
        changes=diff({}, data.model_dump()),
        duplicate_message="A programme with that code already exists.",
    )
    await partner_marketing_service.programme_saved(session, program)
    return program


async def update_program(
    session: AsyncSession,
    request: Request,
    current: CurrentUser,
    program_id: uuid.UUID,
    data: ProgramUpdate,
) -> Program:
    """Rename, re-country or (de)activate a programme."""
    program = await session.get(Program, program_id)
    if program is None or program.organization_id != current.organization_id:
        raise not_found("Programme")
    before = _fields(program, _PROGRAM_FIELDS)
    for field, value in data.model_dump(exclude_unset=True).items():
        if field in _PROGRAM_REQUIRED and value is None:
            raise invalid("required", f"{field} can't be empty.")
        setattr(program, field, value)
    await _save(
        session,
        request,
        current,
        entity_type="program",
        entity_id=program.id,
        action="update",
        changes=diff(before, _fields(program, _PROGRAM_FIELDS)),
        duplicate_message="Conflicting programme details.",
    )
    await partner_marketing_service.programme_saved(session, program)
    return program


# --- Programme routes (investment options) --------------------------------------------

_ROUTE_FIELDS = ["name", "minimum_investment", "currency", "is_active"]
_ROUTE_TAKEN = "This programme already has a route with that name."


async def _program(session: AsyncSession, current: CurrentUser, program_id: uuid.UUID) -> Program:
    program = await session.get(Program, program_id)
    if program is None or program.organization_id != current.organization_id:
        raise not_found("Programme")
    return program


async def list_program_routes(
    session: AsyncSession, current: CurrentUser, program_id: uuid.UUID
) -> list[ProgramRoute]:
    """A programme's investment routes, in display order."""
    await _program(session, current, program_id)
    return list(
        await session.scalars(
            select(ProgramRoute)
            .where(ProgramRoute.program_id == program_id)
            .order_by(ProgramRoute.sort_order, ProgramRoute.name)
        )
    )


async def create_program_route(
    session: AsyncSession,
    request: Request,
    current: CurrentUser,
    program_id: uuid.UUID,
    data: ProgramRouteCreate,
) -> ProgramRoute:
    """Add an investment route at the end of the programme's list."""
    await _program(session, current, program_id)
    last = await session.scalar(
        select(func.max(ProgramRoute.sort_order)).where(ProgramRoute.program_id == program_id)
    )
    route = ProgramRoute(
        organization_id=current.organization_id,
        program_id=program_id,
        name=data.name.strip(),
        minimum_investment=data.minimum_investment,
        currency=data.currency,
        sort_order=(last or 0) + 1,
    )
    session.add(route)
    await _flush(session, _ROUTE_TAKEN)
    await _save(
        session,
        request,
        current,
        entity_type="program_route",
        entity_id=route.id,
        action="create",
        changes=diff({}, {"program_id": str(program_id), **_fields(route, _ROUTE_FIELDS)}),
        duplicate_message=_ROUTE_TAKEN,
    )
    return route


async def update_program_route(
    session: AsyncSession,
    request: Request,
    current: CurrentUser,
    route_id: uuid.UUID,
    data: ProgramRouteUpdate,
) -> ProgramRoute:
    """Rename, re-price or (de)activate an investment route."""
    route = await session.get(ProgramRoute, route_id)
    if route is None or route.organization_id != current.organization_id:
        raise not_found("Route")
    before = _fields(route, _ROUTE_FIELDS)
    for field, value in data.model_dump(exclude_unset=True).items():
        if field in ("name", "currency", "is_active") and value is None:
            raise invalid("required", f"{field.replace('_', ' ').capitalize()} can't be empty.")
        setattr(route, field, value.strip() if isinstance(value, str) else value)
    await _save(
        session,
        request,
        current,
        entity_type="program_route",
        entity_id=route.id,
        action="update",
        changes=diff(before, _fields(route, _ROUTE_FIELDS)),
        duplicate_message=_ROUTE_TAKEN,
    )
    return route
