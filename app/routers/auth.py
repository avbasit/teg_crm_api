"""`/auth`: sign in, sign out, current user, change password."""

from dataclasses import asdict
from urllib.parse import urlsplit

from fastapi import APIRouter, Request, Response, status

from app.core.config import get_settings
from app.core.database import DbSession
from app.dependencies import CurrentUserDep, SessionUserDep
from app.repositories import identity_repository
from app.schemas.auth import (
    ChangePasswordRequest,
    LoginRequest,
    MenuItem,
    MenuRightsOut,
    MeResponse,
    MeUser,
    ProfileUpdate,
)
from app.schemas.common import ErrorResponse
from app.services import auth_service
from app.services.access import CurrentUser, build_menu_tree

router = APIRouter(prefix="/auth", tags=["auth"])

ERRORS = {
    401: {"model": ErrorResponse},
    403: {"model": ErrorResponse},
    422: {"model": ErrorResponse},
    423: {"model": ErrorResponse},
}


def shared_cookie_domain(request: Request) -> str | None:
    """The domain to share the session cookie on, if the browser is on it.

    The browser's page address comes from ``Origin`` (sent with POSTs and cross-origin
    requests) or ``Referer``. A cookie for ``.tegconsultancy.com`` set while on
    tegcrm.vercel.app would be rejected by the browser, so those keep a host-only one.
    """
    domain = (get_settings().session_cookie_domain or "").strip().lower()
    if not domain:
        return None
    page = request.headers.get("origin") or request.headers.get("referer") or ""
    host = (urlsplit(page).hostname or "").lower()
    bare = domain.lstrip(".")
    return domain if host and (host == bare or host.endswith(f".{bare}")) else None


def _set_session_cookie(response: Response, token: str, request: Request) -> None:
    settings = get_settings()
    domain = shared_cookie_domain(request)
    if domain:  # drop an older host-only cookie, so the browser never holds two
        response.delete_cookie(
            settings.session_cookie_name,
            path="/",
            httponly=True,
            secure=settings.secure_cookies,
            samesite="lax",
        )
    response.set_cookie(
        settings.session_cookie_name,
        token,
        max_age=settings.session_max_days * 24 * 3600,  # server-side expiry is the real limit
        httponly=True,
        secure=settings.secure_cookies,
        samesite="lax",
        path="/",
        domain=domain,
    )


def _clear_session_cookie(response: Response) -> None:
    settings = get_settings()
    domains = [None, (settings.session_cookie_domain or "").strip() or None]
    for domain in dict.fromkeys(domains):  # host-only and shared, whichever the browser has
        response.delete_cookie(
            settings.session_cookie_name,
            path="/",
            domain=domain,
            httponly=True,
            secure=settings.secure_cookies,
            samesite="lax",
        )


async def _me(session: DbSession, current: CurrentUser) -> MeResponse:
    menus = await identity_repository.get_menus(session)
    return MeResponse(
        user=MeUser.model_validate(current.user),
        permissions={
            key: MenuRightsOut(**asdict(rights)) for key, rights in current.rights.items()
        },
        menus=[MenuItem.model_validate(item) for item in build_menu_tree(menus, current)],
    )


@router.post("/login", response_model=MeResponse, responses=ERRORS, summary="Sign in")
async def login(
    body: LoginRequest, request: Request, response: Response, session: DbSession
) -> MeResponse:
    """Check username and password, then set the session cookie.

    After 5 wrong passwords the account locks for 15 minutes (423). If
    `user.must_change_password` is true, the app must show the change-password
    screen: every other endpoint answers 403 `password_change_required` until then.
    """
    current, token = await auth_service.login(session, request, body.username, body.password)
    _set_session_cookie(response, token, request)
    return await _me(session, current)


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT, summary="Sign out")
async def logout(
    request: Request, response: Response, session: DbSession, current: SessionUserDep
) -> Response:
    """End the current session and clear the cookie."""
    await auth_service.logout(session, request, current)
    response.status_code = status.HTTP_204_NO_CONTENT
    _clear_session_cookie(response)
    return response


@router.get("/me", response_model=MeResponse, responses=ERRORS, summary="Current user")
async def me(
    request: Request, response: Response, session: DbSession, current: SessionUserDep
) -> MeResponse:
    """Who is signed in, their rights per menu and the sidebar they should see.

    Other TEG apps (calculators.tegconsultancy.com) call this to check the shared
    sign-in. On TEG's domain it also moves an older host-only cookie to the shared one.
    """
    token = request.cookies.get(get_settings().session_cookie_name)
    if token and shared_cookie_domain(request):
        _set_session_cookie(response, token, request)
    return await _me(session, current)


@router.patch(
    "/me",
    response_model=MeResponse,
    responses={409: {"model": ErrorResponse}, **ERRORS},
    summary="Update my profile",
)
async def update_me(
    body: ProfileUpdate, request: Request, session: DbSession, current: CurrentUserDep
) -> MeResponse:
    """Change your own name, email or phone (My Account). Your role is changed by an admin."""
    await auth_service.update_profile(
        session, request, current, body.model_dump(exclude_unset=True)
    )
    return await _me(session, current)


@router.post(
    "/change-password",
    status_code=status.HTTP_204_NO_CONTENT,
    responses=ERRORS,
    summary="Change my password",
)
async def change_password(
    body: ChangePasswordRequest, request: Request, session: DbSession, current: SessionUserDep
) -> Response:
    """Set a new password (min. 10 characters, not containing the username).

    Clears the forced-change flag and signs out the user's other sessions.
    """
    await auth_service.change_password(
        session, request, current, body.current_password, body.new_password
    )
    return Response(status_code=status.HTTP_204_NO_CONTENT)
