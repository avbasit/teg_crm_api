"""Sign-in and current-user schemas."""

import uuid
from datetime import datetime

from pydantic import BaseModel, Field

from app.schemas.common import ApiModel


class LoginRequest(BaseModel):
    """`POST /auth/login`."""

    username: str = Field(min_length=1, max_length=150)
    password: str = Field(min_length=1, max_length=256)


class ChangePasswordRequest(BaseModel):
    """`POST /auth/change-password`."""

    current_password: str = Field(min_length=1, max_length=256)
    new_password: str = Field(min_length=1, max_length=256)


class ProfileUpdate(BaseModel):
    """`PATCH /auth/me`: your own name and contact details (send only what changes)."""

    full_name: str | None = Field(default=None, min_length=1, max_length=150)
    email: str | None = Field(default=None, pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$", max_length=254)
    phone: str | None = Field(default=None, max_length=40)


class RoleSummary(ApiModel):
    """Role as shown next to a user."""

    id: uuid.UUID
    key: str
    name: str
    hierarchy_level: int
    data_scope: str


class MeUser(ApiModel):
    """The signed-in user's own details."""

    id: uuid.UUID
    staff_code: str
    username: str
    full_name: str
    email: str | None
    phone: str | None
    avatar_url: str | None
    must_change_password: bool
    role: RoleSummary
    second_role: RoleSummary | None = None


class MenuRightsOut(BaseModel):
    """Rights on one menu."""

    view: bool
    create: bool
    edit: bool
    delete: bool
    export: bool
    assign: bool
    data_scope: str


class MenuItem(BaseModel):
    """Sidebar entry the user may open."""

    key: str
    label: str
    route: str | None
    icon: str | None
    children: list["MenuItem"] = []


class TwoFactorStatus(BaseModel):
    """The signed-in user's two-step sign-in."""

    enabled: bool
    enabled_at: datetime | None
    required_from: datetime | None
    """From then on staff can't use the CRM without it (the grace period ends)."""
    setup_required: bool
    """Past the deadline and not set up: every endpoint but ``/auth/*`` answers 403."""
    recovery_codes_left: int


class MeResponse(BaseModel):
    """`GET /auth/me`: who is signed in, what they may do, and their sidebar."""

    user: MeUser
    permissions: dict[str, MenuRightsOut]
    menus: list[MenuItem]
    two_factor: TwoFactorStatus | None = None


class LoginCodeRequest(BaseModel):
    """`POST /auth/login/code`: the authenticator code (or a recovery code)."""

    code: str = Field(min_length=6, max_length=20)
    trust_device: bool = False


class CodeIn(BaseModel):
    """A code from the authenticator app."""

    code: str = Field(min_length=6, max_length=10)


class TwoFactorSetup(BaseModel):
    """A secret to add to the authenticator app."""

    secret: str
    """For typing in by hand, in groups of four."""
    uri: str
    qr_svg: str
    replacing: bool
    """Moving to a new phone: the old app stops working once the new code is entered."""


class RecoveryCodes(BaseModel):
    """One-time recovery codes, shown once."""

    codes: list[str]


class StaffTwoFactor(BaseModel):
    """A staff member on Settings > Security."""

    id: uuid.UUID
    full_name: str
    username: str
    role: str
    enabled_at: datetime | None
    recovery_codes_left: int
    trusted_devices: int
    last_login_at: datetime | None


class SecuritySettings(BaseModel):
    """Settings > Security."""

    two_factor_required_from: datetime | None
    can_edit: bool
    staff: list[StaffTwoFactor]


class SecurityIn(BaseModel):
    """Change the date from which two-step sign-in is required."""

    two_factor_required_from: datetime
