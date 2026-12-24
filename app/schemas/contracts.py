"""Client contracts: settings (phase C0). Templates, contracts and signing come in C1-C3."""

import uuid

from pydantic import BaseModel, Field, field_validator

from app.schemas.common import ApiModel

DEFAULT_COMPANY = "T E G Management Consultancy Co. LLC"


def _blank_to_none(value: str | None) -> str | None:
    if value is None:
        return None
    value = value.strip()
    return value or None


class SignatoryOption(ApiModel):
    """An active Super Admin who may be the TEG signatory."""

    id: uuid.UUID
    full_name: str


class ContractSettingsIn(BaseModel):
    """`PUT /contracts/settings`: the TEG party printed on every client contract."""

    company_name: str = Field(min_length=1, max_length=150)
    company_address: str | None = Field(default=None, max_length=500)
    licence_number: str | None = Field(default=None, max_length=60)
    signatory_user_id: uuid.UUID | None = Field(
        default=None, description="Must be an active Super Admin; only they countersign."
    )
    signatory_title: str | None = Field(default=None, max_length=100)

    _clean = field_validator("company_address", "licence_number", "signatory_title", mode="before")(
        _blank_to_none
    )


class ContractSettingsOut(ContractSettingsIn):
    """The TEG party, the signatory's name and who can be chosen as signatory."""

    signatory_name: str | None = None
    signatory_options: list[SignatoryOption] = []
    complete: bool = Field(
        default=False, description="Company, address and signatory are all filled in."
    )
