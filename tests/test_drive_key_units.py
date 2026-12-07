"""Reading the Google service account key as pasted into Vercel (no network, no database)."""

import base64
import json

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from app.integrations.drive import DriveNotConfiguredError, GoogleDrive

BACKSLASH_N = "\\n"  # the two characters a backslash and an n


def _key_data() -> dict[str, str]:
    """A throwaway key with the fields Google puts in the downloaded file."""
    pem = (
        rsa.generate_private_key(public_exponent=65537, key_size=2048)
        .private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
        .decode()
    )
    return {
        "type": "service_account",
        "project_id": "test",
        "client_email": "crm@test.iam.gserviceaccount.com",
        "private_key": pem,
    }


def test_key_file_pasted_in_common_ways_is_accepted():
    data = _key_data()
    original = json.dumps(data, indent=2)  # as downloaded: line breaks escaped in the key
    pem_with_text_breaks = data["private_key"].replace("\n", BACKSLASH_N)
    for pasted in (
        original,
        "  " + original + "\n",
        json.dumps(original),  # the whole file as a quoted JSON string
        f"'{original}'",
        base64.b64encode(original.encode()).decode(),
        original.replace(BACKSLASH_N, "\n"),  # escapes turned into real line breaks
        json.dumps({**data, "private_key": pem_with_text_breaks}),  # escaped twice
        original.replace("\n", "\r\n"),
    ):
        drive = GoogleDrive(pasted, "root")
        assert drive._email == data["client_email"]  # noqa: SLF001


@pytest.mark.parametrize(
    ("pasted", "message"),
    [
        ("my-key-id-123", "should start with {"),
        ('{"client_email": "x@y", "private_key": "-----BEGIN', "not complete JSON"),
        ('{"type": "authorized_user", "client_id": "1"}', "not a service account key"),
        ('{"type": "service_account", "client_email": "x@y"}', "missing private_key"),
        ('{"client_email": "x@y", "private_key": "not a key"}', "private_key can't be read"),
    ],
)
def test_wrong_pastes_say_what_is_wrong(pasted, message):
    with pytest.raises(DriveNotConfiguredError, match=message):
        GoogleDrive(pasted, "root")
