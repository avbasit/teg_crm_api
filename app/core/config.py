"""Application settings, loaded from environment variables (and ``.env`` locally).

On Vercel the Neon integration injects ``DATABASE_URL`` (and ``POSTGRES_URL``);
locally it comes from the git-ignored ``.env`` at the repository root.

Settings never raise at import time: a missing or odd value must not crash the
whole function. ``/api/v1/health`` reports configuration problems instead.
"""

import os
from functools import lru_cache
from pathlib import Path

from pydantic import AliasChoices, Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

REPO_ROOT = Path(__file__).resolve().parents[2]

_ENV_ALIASES = {"development": "local", "dev": "local", "prod": "production"}


class Settings(BaseSettings):
    """Typed runtime configuration.

    Attributes:
        app_env: ``local`` / ``preview`` / ``production``. Taken from ``APP_ENV``,
            falling back to Vercel's ``VERCEL_ENV``; ``production`` hides the docs.
        database_url: Neon *pooled* connection string (PgBouncer); ``None`` if unset.
        organization_slug: Tenant served by this deployment.
        api_prefix: Path prefix for every versioned route.
    """

    model_config = SettingsConfigDict(env_file=REPO_ROOT / ".env", extra="ignore")

    app_env: str = Field(default_factory=lambda: os.environ.get("VERCEL_ENV") or "local")
    database_url: str | None = Field(
        default=None, validation_alias=AliasChoices("DATABASE_URL", "POSTGRES_URL")
    )
    organization_slug: str = "teg"
    api_prefix: str = "/api/v1"
    public_api_url: str | None = "https://crm.tegconsultancy.com"
    """Public address shown in webhook URLs and snippets. TEG's own domain proxies
    ``/api/v1/*`` to this API, so these addresses never change if Vercel's do.
    Set to an empty value to use the request's own address (local development)."""
    public_web_url: str = "https://crm.tegconsultancy.com"
    """The web app. OAuth callbacks go through it so the session cookie is present."""

    # One sign-in for TEG's apps (CRM and calculators.tegconsultancy.com, same database).
    session_cookie_domain: str | None = ".tegconsultancy.com"
    """The session cookie is shared with every app on this domain, but only when the
    browser is on it (tegcrm.vercel.app and localhost keep a host-only cookie).
    Set to an empty value to never share it."""
    linked_app_origins: list[str] = ["https://calculators.tegconsultancy.com"]
    """Other TEG apps allowed to read who is signed in (`GET /auth/me`) and sign out
    from the browser (CORS with credentials, on `/auth/me` and `/auth/logout` only)."""

    # Ad platform integrations (Phase 5). Secrets live only in Vercel / .env.
    meta_app_id: str | None = None
    meta_app_secret: str | None = None
    meta_config_id: str | None = None
    """Facebook Login for Business configuration (the permissions TEG CRM asks for)."""
    meta_webhook_verify_token: str | None = None
    meta_graph_version: str = "v23.0"
    integrations_secret_key: str | None = None
    """Encrypts platform tokens at rest; losing it means reconnecting the platforms."""
    cron_secret: str | None = None
    """Bearer token GitHub Actions sends to /jobs/*."""

    # B2B Collaborator Portal (partners.tegconsultancy.com pages under /partner).
    resend_api_key: str | None = None
    partner_email_from: str = "TEG Consultancy <partners@tegconsultancy.com>"
    alert_email_from: str | None = None
    """Sender of staff alert emails (a Resend-verified address); PARTNER_EMAIL_FROM if unset."""
    vapid_public_key: str | None = None
    """Web push (alerts on phones): the VAPID key pair and a contact (mailto:...)."""
    vapid_private_key: str | None = None
    vapid_subject: str = "mailto:partners@tegconsultancy.com"
    google_service_account_json: str | None = None
    """The service account's JSON key (one line). It must be Content Manager on the B2B
    Shared Drive folder."""
    b2b_drive_root_folder_id: str | None = None
    partner_cookie_name: str = "teg_partner_session"
    partner_session_hours: int = 12
    partner_session_max_days: int = 7
    partner_verify_hours: int = 48
    partner_reset_minutes: int = 60
    partner_link_secret: str | None = None
    """Signs the Partner Portal's 60-second "Open calculators" link. The calculators app holds
    the same value; without it the button answers 503."""
    calculators_url: str = "https://calculators.tegconsultancy.com"
    """Where "Open calculators" goes (no trailing slash)."""

    @property
    def meta_configured(self) -> bool:
        """Whether the Meta app's settings are present."""
        return bool(
            self.meta_app_id
            and self.meta_app_secret
            and self.meta_webhook_verify_token
            and self.integrations_secret_key
        )

    # Sessions (opaque token in an httpOnly cookie; see ADR 0003)
    session_cookie_name: str = "teg_session"
    session_idle_hours: int = 12
    """Session ends after this long without activity."""
    session_max_days: int = 7
    """Hard limit: sign in again after this, however active."""

    # Brute-force protection
    login_max_failures: int = 5
    login_lockout_minutes: int = 15

    @property
    def secure_cookies(self) -> bool:
        """Mark cookies ``Secure`` everywhere except plain-HTTP local development."""
        return self.app_env != "local"

    @field_validator("app_env")
    @classmethod
    def _normalise_app_env(cls, value: str) -> str:
        value = value.strip().lower()
        return _ENV_ALIASES.get(value, value)

    @field_validator("database_url")
    @classmethod
    def _blank_url_is_none(cls, value: str | None) -> str | None:
        return value.strip() or None if value else None


@lru_cache
def get_settings() -> Settings:
    """Return the process-wide settings instance (read once, then cached)."""
    return Settings()
