"""Request dependencies: the signed-in user and permission checks.

Usage in a router::

    @router.get("", dependencies=[RequirePermission("users", "view")])
    async def list_users(current: CurrentUserDep, session: DbSession): ...
"""

from typing import Annotated

from fastapi import Depends, Request

from app.core.config import get_settings
from app.core.database import DbSession
from app.core.errors import AppError, forbidden
from app.services import auth_service, partner_auth_service, two_factor
from app.services.access import Action, CurrentUser
from app.services.partner_auth_service import PartnerContext

NOT_SIGNED_IN = AppError(401, "not_authenticated", "Please sign in to continue.")
PASSWORD_CHANGE_REQUIRED = AppError(
    403, "password_change_required", "Please set a new password before continuing."
)


async def get_session_user(request: Request, session: DbSession) -> CurrentUser:
    """The signed-in user, even if they still have to change their password."""
    token = request.cookies.get(get_settings().session_cookie_name)
    if not token:
        raise NOT_SIGNED_IN
    current = await auth_service.authenticate(session, token)
    if current is None:
        raise NOT_SIGNED_IN
    return current


async def get_current_user(
    current: Annotated[CurrentUser, Depends(get_session_user)],
    session: DbSession,
) -> CurrentUser:
    """The signed-in user, blocked until a forced password change and 2FA set-up are done."""
    if current.user.must_change_password:
        raise PASSWORD_CHANGE_REQUIRED
    if await two_factor.setup_required(session, current.user):
        raise two_factor.SETUP_REQUIRED
    return current


SessionUserDep = Annotated[CurrentUser, Depends(get_session_user)]
"""Signed-in user; allowed while a password change is pending (me, logout, change password)."""

CurrentUserDep = Annotated[CurrentUser, Depends(get_current_user)]
"""Signed-in user with a usable account. Use for every normal endpoint."""


def RequirePermission(menu_key: str, action: Action) -> object:  # noqa: N802 - reads as a declaration
    """Dependency that rejects the request unless the user has ``action`` on ``menu_key``."""

    async def check(current: CurrentUserDep) -> CurrentUser:
        if not current.can(menu_key, action):
            raise forbidden()
        return current

    return Depends(check)


# --- Partner portal (separate cookie: a partner session never passes a staff check) ---------

NOT_SIGNED_IN_PARTNER = AppError(401, "not_authenticated", "Please sign in to the Partner Portal.")


async def get_partner(request: Request, session: DbSession) -> PartnerContext:
    """The signed-in partner (from ``teg_partner_session``)."""
    token = request.cookies.get(get_settings().partner_cookie_name)
    if not token:
        raise NOT_SIGNED_IN_PARTNER
    context = await partner_auth_service.authenticate(session, token)
    if context is None:
        raise NOT_SIGNED_IN_PARTNER
    return context


PartnerDep = Annotated[PartnerContext, Depends(get_partner)]
"""Signed-in partner. Every partner query must use ``partner.partner_id``, never a request value."""
