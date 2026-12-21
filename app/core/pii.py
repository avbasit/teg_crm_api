"""Encryption of personal data at rest (PR-SEC2): passport numbers, dates of birth, 2FA secrets.

Values are encrypted with :mod:`app.core.secret_box` (Fernet, key from
``INTEGRATIONS_SECRET_KEY``). Fernet tokens start with ``gAAAAA``; anything else is a value
written before encryption was switched on, and is read as it is (the hourly backfill
encrypts those rows). Local development without a key stores values as they are; every
other environment refuses to.
"""

import hashlib
import hmac
import re
from datetime import date
from typing import Any

from sqlalchemy import Text
from sqlalchemy.types import TypeDecorator

from app.core import secret_box
from app.core.config import get_settings

TOKEN_PREFIX = "gAAAAA"
_NOT_ALNUM = re.compile(r"[^A-Z0-9]")


def _has_key() -> bool:
    if get_settings().integrations_secret_key:
        return True
    if get_settings().app_env == "local":
        return False
    raise secret_box.SecretBoxError("INTEGRATIONS_SECRET_KEY is needed to store personal data.")


def is_sealed(value: str | None) -> bool:
    """Whether a stored value is encrypted."""
    return bool(value) and str(value).startswith(TOKEN_PREFIX)


def seal(value: str | None) -> str | None:
    """Encrypt ``value`` for storage (as it is in local development without a key)."""
    if value is None or is_sealed(value) or not _has_key():
        return value
    return secret_box.encrypt(value)


def unseal(value: str | None) -> str | None:
    """Decrypt a stored value (one written before encryption is returned as it is)."""
    if not is_sealed(value):
        return value
    return secret_box.decrypt(str(value))


def passport_hash(number: str | None) -> str | None:
    """HMAC-SHA256 of a passport number (upper case, letters and digits only), for search."""
    if not number:
        return None
    normal = _NOT_ALNUM.sub("", number.upper())
    if not normal:
        return None
    key = get_settings().integrations_secret_key or "local-development"
    return hmac.new(key.encode(), normal.encode(), hashlib.sha256).hexdigest()


class EncryptedText(TypeDecorator[str]):
    """A text column stored encrypted."""

    impl = Text
    cache_ok = True

    def process_bind_param(self, value: Any, dialect: Any) -> str | None:  # noqa: ARG002
        """Encrypt on the way in."""
        return seal(value)

    def process_result_value(self, value: Any, dialect: Any) -> str | None:  # noqa: ARG002
        """Decrypt on the way out."""
        return unseal(value)


class EncryptedDate(TypeDecorator[date]):
    """A date stored as encrypted ISO text."""

    impl = Text
    cache_ok = True

    def process_bind_param(self, value: Any, dialect: Any) -> str | None:  # noqa: ARG002
        """Encrypt on the way in."""
        if value is None:
            return None
        text = value.isoformat() if isinstance(value, date) else str(value)
        return seal(text)

    def process_result_value(self, value: Any, dialect: Any) -> date | None:  # noqa: ARG002
        """Decrypt on the way out."""
        text = unseal(value)
        return date.fromisoformat(text) if text else None
