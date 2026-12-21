"""`/auth`: sign in, sign out, current user, change password."""

from dataclasses import asdict
from urllib.parse import urlsplit

from fastapi import APIRouter, Request, Response, status
from fastapi.responses import JSONResponse

from app.core.config import get_settings
from app.core.database import DbSession
from app.dependencies import CurrentUserDep, SessionUserDep
from app.repositories import identity_repository
from app.schemas.auth import (
    ChangePasswordRequest,
    CodeIn,
    LoginCodeRequest,
    LoginRequest,
    MenuItem,
    MenuRightsOut,
    MeResponse,
    MeUser,
    ProfileUpdate,
    RecoveryCodes,
    TwoFactorSetup,
)
from app.schemas.common import ErrorResponse
from app.services import auth_service, two_factor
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
        two_factor=await two_factor.status_of(session, current.user),
    )


def _set_short_cookie(response: Response, name: str, value: str, max_age: int) -> None:
    response.set_cookie(
        name,
        value,
        max_age=max_age,
        httponly=True,
        secure=get_settings().secure_cookies,
        samesite="lax",
        path="/",
    )


def _drop_cookie(response: Response, name: str) -> None:
    response.delete_cookie(
        name, path="/", httponly=True, secure=get_settings().secure_cookies, samesite="lax"
    )


@router.post("/login", response_model=MeResponse, responses=ERRORS, summary="Sign in")
async def login(
    body: LoginRequest, request: Request, response: Response, session: DbSession
) -> MeResponse | JSONResponse:
    """Check username and password, then set the session cookie.

    After 5 wrong passwords the account locks for 15 minutes (423). If
    `user.must_change_password` is true, the app must show the change-password
    screen: every other endpoint answers 403 `password_change_required` until then.

    With two-step sign-in on (and this browser not trusted) it answers 401
    `two_factor_required` and sets a 10-minute cookie: send the code to `/auth/login/code`.
    """
    try:
        current, token = await auth_service.login(
            session,
            request,
            body.username,
            body.password,
            request.cookies.get(two_factor.TRUST_COOKIE),
        )
    except two_factor.CodeRequired as needed:
        answer = JSONResponse(
            status_code=401,
            content={
                "detail": "Enter the 6-digit code from your authenticator app.",
                "code": "two_factor_required",
            },
        )
        _set_short_cookie(
            answer, two_factor.CHALLENGE_COOKIE, needed.challenge, two_factor.CHALLENGE_SECONDS
        )
        return answer
    _set_session_cookie(response, token, request)
    return await _me(session, current)


@router.post(
    "/login/code", response_model=MeResponse, responses=ERRORS, summary="Sign in: the code"
)
async def login_code(
    body: LoginCodeRequest, request: Request, response: Response, session: DbSession
) -> MeResponse:
    """The second step: a code from the authenticator app, or a one-time recovery code.

    Wrong codes count towards the same 5-attempt lock as passwords. `trust_device` skips
    the code on this browser for 30 days.
    """
    current, token, trusted = await auth_service.login_with_code(
        session,
        request,
        request.cookies.get(two_factor.CHALLENGE_COOKIE),
        body.code,
        body.trust_device,
    )
    _set_session_cookie(response, token, request)
    _drop_cookie(response, two_factor.CHALLENGE_COOKIE)
    if trusted:
        _set_short_cookie(
            response, two_factor.TRUST_COOKIE, trusted, two_factor.TRUST_DAYS * 24 * 3600
        )
    return await _me(session, current)


@router.post(
    "/2fa/setup", response_model=TwoFactorSetup, responses=ERRORS, summary="Start 2FA set-up"
)
async def two_factor_setup(session: DbSession, current: SessionUserDep) -> TwoFactorSetup:
    """A new authenticator secret and its QR code (nothing changes until a code is entered)."""
    return await two_factor.start_setup(session, current)


@router.post("/2fa/enable", response_model=RecoveryCodes, responses=ERRORS, summary="Switch 2FA on")
async def two_factor_enable(
    body: CodeIn, request: Request, session: DbSession, current: SessionUserDep
) -> RecoveryCodes:
    """Check a code from the scanned secret, switch it on and return 10 recovery codes (once)."""
    return await two_factor.enable(session, request, current, body.code)


@router.post(
    "/2fa/recovery-codes",
    response_model=RecoveryCodes,
    responses=ERRORS,
    summary="New recovery codes",
)
async def two_factor_codes(
    body: CodeIn, request: Request, session: DbSession, current: SessionUserDep
) -> RecoveryCodes:
    """Replace the recovery codes (the old ones stop working); needs a code from the app."""
    return await two_factor.new_codes(session, request, current, body.code)


@router.post(
    "/2fa/forget-devices",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Forget trusted devices",
)
async def two_factor_forget(
    request: Request, response: Response, session: DbSession, current: SessionUserDep
) -> Response:
    """Ask for the code again on every browser at the next sign-in."""
    await two_factor.forget_devices(session, request, current)
    response.status_code = status.HTTP_204_NO_CONTENT
    _drop_cookie(response, two_factor.TRUST_COOKIE)
    return response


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
