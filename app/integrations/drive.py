"""Google Drive client for the B2B partner folders (a Shared Drive, via a service account).

The service account signs its own OAuth token request (JWT, RS256) with ``cryptography``,
so no Google library is needed. All calls pass ``supportsAllDrives=true``: the root folder
is on a Shared Drive, because a service account has no storage of its own.

Large files never pass through the API (Vercel caps request bodies at about 4.5 MB):
:meth:`DriveApi.start_upload` opens a *resumable upload session* and the browser sends the
file straight to Google. Opening the session with the browser's ``Origin`` lets Google
answer the browser's upload with CORS headers.

Tests and local runs use :class:`FakeDrive` (in memory), chosen by :func:`get_drive`.
"""

import base64
import hashlib
import json
import time
import uuid
from dataclasses import dataclass
from typing import Any, Protocol

import httpx
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa

from app.core.config import get_settings

SCOPE = "https://www.googleapis.com/auth/drive"
TOKEN_URL = "https://oauth2.googleapis.com/token"  # noqa: S105 - an address, not a secret
API = "https://www.googleapis.com/drive/v3"
UPLOAD = "https://www.googleapis.com/upload/drive/v3"
FOLDER_MIME = "application/vnd.google-apps.folder"
FILE_FIELDS = "id,name,mimeType,size,parents,md5Checksum"


class DriveError(Exception):
    """Google Drive refused or failed a request."""


class DriveNotConfiguredError(DriveError):
    """The service account key or root folder is missing (Vercel environment variables)."""


@dataclass
class DriveFile:
    """What the CRM needs to know about a stored file."""

    id: str
    name: str
    mime_type: str
    size: int
    parents: list[str]
    md5: str | None = None


@dataclass
class ChunkResult:
    """Where a resumable upload stands after a relayed chunk (or a status check)."""

    done: bool
    file_id: str | None
    received: int


def is_upload_url(url: str) -> bool:
    """Only Google resumable-upload sessions (or the local fake) may be relayed."""
    if url.startswith("fake-drive://"):
        return True
    return url.startswith(f"{UPLOAD}/files?") and "upload_id=" in url


class DriveApi(Protocol):
    """What the CRM needs from Drive (real client and fake both provide it)."""

    @property
    def root_folder_id(self) -> str: ...  # noqa: D102
    async def create_folder(self, name: str, parent_id: str) -> str: ...  # noqa: D102
    async def start_upload(  # noqa: D102
        self, name: str, mime_type: str, size: int, parent_id: str, origin: str | None
    ) -> str: ...
    async def upload_bytes(  # noqa: D102
        self, name: str, mime_type: str, data: bytes, parent_id: str
    ) -> str: ...
    async def get_file(self, file_id: str) -> DriveFile: ...  # noqa: D102
    async def download(self, file_id: str) -> bytes: ...  # noqa: D102
    async def download_range(self, file_id: str, start: int, end: int) -> bytes: ...  # noqa: D102
    async def list_in_folders(self, folder_ids: list[str]) -> list[DriveFile]: ...  # noqa: D102
    async def list_children(self, folder_ids: list[str]) -> list[DriveFile]: ...  # noqa: D102
    async def delete(self, file_id: str) -> None: ...  # noqa: D102
    async def rename(self, file_id: str, name: str) -> None: ...  # noqa: D102
    async def copy(self, file_id: str, name: str, parent_id: str) -> str: ...  # noqa: D102
    async def upload_chunk(  # noqa: D102
        self, upload_url: str, data: bytes, start: int, total: int
    ) -> ChunkResult: ...


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _file(data: dict[str, Any]) -> DriveFile:
    return DriveFile(
        id=data["id"],
        name=data.get("name", ""),
        mime_type=data.get("mimeType", ""),
        size=int(data.get("size") or 0),
        parents=list(data.get("parents") or []),
        md5=data.get("md5Checksum"),
    )


def read_key_json(raw: str) -> dict[str, Any]:
    """Parse the service account key as pasted into Vercel, forgiving common paste changes.

    Accepts the file as is, wrapped in quotes, base64-encoded, or with real line breaks
    inside the private key. Errors say what is wrong without showing any secret.
    """
    text = raw.strip().lstrip("﻿")
    if len(text) >= 2 and text[0] == text[-1] == "'":  # wrapped in single quotes
        text = text[1:-1].strip()
    if not text.startswith(("{", '"')):
        try:
            text = base64.b64decode(text, validate=True).decode().strip()
        except Exception:  # noqa: BLE001
            raise DriveNotConfiguredError(
                "GOOGLE_SERVICE_ACCOUNT_JSON doesn't look like the key file: it should start "
                "with { (the whole .json file Google downloaded)."
            ) from None
    try:
        key = json.loads(text, strict=False)  # tolerate real line breaks inside strings
    except ValueError:
        raise DriveNotConfiguredError(
            "GOOGLE_SERVICE_ACCOUNT_JSON is not complete JSON. Paste the whole key file again, "
            "from the first { to the last }."
        ) from None
    if isinstance(key, str):  # JSON pasted as a quoted string
        return read_key_json(key)
    if not isinstance(key, dict):
        raise DriveNotConfiguredError("GOOGLE_SERVICE_ACCOUNT_JSON is not the key file.")
    if key.get("type") not in (None, "service_account"):
        raise DriveNotConfiguredError(
            f"GOOGLE_SERVICE_ACCOUNT_JSON is a '{key.get('type')}' file, not a service account key."
        )
    missing = [k for k in ("client_email", "private_key") if not key.get(k)]
    if missing:
        raise DriveNotConfiguredError(
            f"GOOGLE_SERVICE_ACCOUNT_JSON is missing {', '.join(missing)}. "
            "Paste the whole key file."
        )
    return key


def _pem(value: str) -> str:
    """The PEM text, with escaped or Windows line breaks turned into real ones."""
    return value.replace("\\n", "\n").replace("\r\n", "\n").strip() + "\n"


class GoogleDrive:
    """Drive v3 over HTTPS as the service account."""

    def __init__(self, key_json: str, root_folder_id: str) -> None:
        """Read the service account key (the JSON Google gives when a key is created)."""
        key = read_key_json(key_json)
        self._email: str = key["client_email"]
        try:
            private_key = serialization.load_pem_private_key(
                _pem(key["private_key"]).encode(), password=None
            )
        except Exception as exc:  # noqa: BLE001 - any unreadable key is a setup problem
            raise DriveNotConfiguredError(
                "GOOGLE_SERVICE_ACCOUNT_JSON: the private_key can't be read. Paste the whole "
                "key file again, unchanged."
            ) from exc
        if not isinstance(private_key, rsa.RSAPrivateKey):
            raise DriveNotConfiguredError("The service account key is not an RSA key.")
        self._key: rsa.RSAPrivateKey | None = private_key
        self._root = root_folder_id
        self._token: str | None = None
        self._token_expires = 0.0

    @classmethod
    def with_access_token(cls, token: str, root_folder_id: str) -> "GoogleDrive":
        """Use an access token obtained elsewhere instead of a key.

        GitHub Actions gets one from Google with keyless sign-in (Workload Identity
        Federation), where the organisation does not allow service account keys. It
        lasts about an hour and is not renewed.
        """
        drive = cls.__new__(cls)
        drive._email = ""
        drive._key = None
        drive._root = root_folder_id
        drive._token = token
        drive._token_expires = time.time() + 3300
        return drive

    @property
    def root_folder_id(self) -> str:
        """The B2B root folder (on the Shared Drive)."""
        return self._root

    async def _access_token(self) -> str:
        if self._token and time.time() < self._token_expires - 60:
            return self._token
        if self._key is None:
            raise DriveError("The Google access token has expired; run the job again.")
        now = int(time.time())
        header = _b64(json.dumps({"alg": "RS256", "typ": "JWT"}).encode())
        claims = _b64(
            json.dumps(
                {
                    "iss": self._email,
                    "scope": SCOPE,
                    "aud": TOKEN_URL,
                    "iat": now,
                    "exp": now + 3600,
                }
            ).encode()
        )
        signature = self._key.sign(
            f"{header}.{claims}".encode(), padding.PKCS1v15(), hashes.SHA256()
        )
        assertion = f"{header}.{claims}.{_b64(signature)}"
        try:
            async with httpx.AsyncClient(timeout=20) as http:
                response = await http.post(
                    TOKEN_URL,
                    data={
                        "grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer",
                        "assertion": assertion,
                    },
                )
        except httpx.HTTPError as exc:
            raise DriveError(f"Couldn't reach Google sign-in: {exc}") from exc
        if response.status_code != 200:
            raise DriveError(
                f"Google sign-in failed ({response.status_code}): {response.text[:300]}"
            )
        body = response.json()
        self._token = body["access_token"]
        self._token_expires = time.time() + int(body.get("expires_in", 3600))
        return self._token

    async def _request(self, method: str, url: str, **kwargs: Any) -> httpx.Response:
        headers = {
            "Authorization": f"Bearer {await self._access_token()}",
            **kwargs.pop("headers", {}),
        }
        params = {"supportsAllDrives": "true", **kwargs.pop("params", {})}
        try:
            async with httpx.AsyncClient(timeout=60) as http:
                response = await http.request(method, url, headers=headers, params=params, **kwargs)
        except httpx.HTTPError as exc:
            raise DriveError(f"Couldn't reach Google Drive: {exc}") from exc
        if response.status_code >= 400:
            raise DriveError(
                f"Drive {method} failed ({response.status_code}): {response.text[:300]}"
            )
        return response

    async def create_folder(self, name: str, parent_id: str) -> str:
        """Create a folder and return its ID."""
        response = await self._request(
            "POST",
            f"{API}/files",
            params={"fields": "id"},
            json={"name": name, "mimeType": FOLDER_MIME, "parents": [parent_id]},
        )
        return response.json()["id"]

    async def start_upload(
        self, name: str, mime_type: str, size: int, parent_id: str, origin: str | None
    ) -> str:
        """Open a resumable upload session; the browser PUTs the file to the returned URL."""
        headers = {"X-Upload-Content-Type": mime_type, "X-Upload-Content-Length": str(size)}
        if origin:
            headers["Origin"] = origin  # Google then allows the browser's upload (CORS)
        response = await self._request(
            "POST",
            f"{UPLOAD}/files",
            headers=headers,
            params={"uploadType": "resumable", "fields": FILE_FIELDS},
            json={"name": name, "parents": [parent_id]},
        )
        location = response.headers.get("location")
        if not location:
            raise DriveError("Drive did not return an upload address.")
        return location

    async def upload_bytes(self, name: str, mime_type: str, data: bytes, parent_id: str) -> str:
        """Upload a small file (generated PDFs) in one request; returns the file ID."""
        boundary = f"teg{uuid.uuid4().hex}"
        meta = json.dumps({"name": name, "parents": [parent_id]})
        body = (
            (
                f"--{boundary}\r\nContent-Type: application/json; charset=UTF-8\r\n\r\n{meta}\r\n"
                f"--{boundary}\r\nContent-Type: {mime_type}\r\n\r\n"
            ).encode()
            + data
            + f"\r\n--{boundary}--\r\n".encode()
        )
        response = await self._request(
            "POST",
            f"{UPLOAD}/files",
            params={"uploadType": "multipart", "fields": "id"},
            headers={"Content-Type": f"multipart/related; boundary={boundary}"},
            content=body,
        )
        return response.json()["id"]

    async def get_file(self, file_id: str) -> DriveFile:
        """A file's name, type, size and parent folders."""
        response = await self._request(
            "GET", f"{API}/files/{file_id}", params={"fields": FILE_FIELDS}
        )
        return _file(response.json())

    async def download(self, file_id: str) -> bytes:
        """The file's contents."""
        response = await self._request("GET", f"{API}/files/{file_id}", params={"alt": "media"})
        return response.content

    async def download_range(self, file_id: str, start: int, end: int) -> bytes:
        """Bytes ``start``..``end`` (inclusive) of the file."""
        response = await self._request(
            "GET",
            f"{API}/files/{file_id}",
            params={"alt": "media"},
            headers={"Range": f"bytes={start}-{end}"},
        )
        return response.content

    async def list_in_folders(self, folder_ids: list[str]) -> list[DriveFile]:
        """Files (not folders, not in the bin) directly inside any of these folders.

        Asks for up to 40 folders per request, so a sync stays a handful of calls.
        """
        files: list[DriveFile] = []
        for start in range(0, len(folder_ids), 40):
            files += await self._list(folder_ids[start : start + 40])
        return files

    async def list_children(self, folder_ids: list[str]) -> list[DriveFile]:
        """Files *and* subfolders (not in the bin) directly inside any of these folders."""
        items: list[DriveFile] = []
        for start in range(0, len(folder_ids), 40):
            items += await self._list(folder_ids[start : start + 40], folders=True)
        return items

    async def _list(self, folder_ids: list[str], *, folders: bool = False) -> list[DriveFile]:
        parents = " or ".join(f"'{folder_id}' in parents" for folder_id in folder_ids)
        kinds = "" if folders else f" and mimeType != '{FOLDER_MIME}'"
        files: list[DriveFile] = []
        page: str | None = None
        while True:
            params = {
                "q": f"({parents}) and trashed = false{kinds}",
                "fields": f"nextPageToken,files({FILE_FIELDS})",
                "includeItemsFromAllDrives": "true",
                "corpora": "allDrives",
                "pageSize": "200",
            }
            if page:
                params["pageToken"] = page
            body = (await self._request("GET", f"{API}/files", params=params)).json()
            files += [_file(item) for item in body.get("files", [])]
            page = body.get("nextPageToken")
            if not page:
                return files

    async def upload_chunk(
        self, upload_url: str, data: bytes, start: int, total: int
    ) -> ChunkResult:
        """Relay part of a browser upload to its resumable session."""
        return await _google_chunk(upload_url, data, start, total)

    async def delete(self, file_id: str) -> None:
        """Move a file or folder to the Shared Drive's bin.

        A Content Manager may trash but not permanently delete on a Shared Drive (Google
        answers a permanent DELETE with 404), and the bin keeps it recoverable for 30 days.
        """
        await self._request(
            "PATCH", f"{API}/files/{file_id}", params={"fields": "id"}, json={"trashed": True}
        )

    async def rename(self, file_id: str, name: str) -> None:
        """Give a file or folder a new name."""
        await self._request(
            "PATCH", f"{API}/files/{file_id}", params={"fields": "id"}, json={"name": name}
        )

    async def copy(self, file_id: str, name: str, parent_id: str) -> str:
        """Copy a file into a folder (Drive copies it server-side); returns the new ID."""
        response = await self._request(
            "POST",
            f"{API}/files/{file_id}/copy",
            params={"fields": "id"},
            json={"name": name, "parents": [parent_id]},
        )
        return response.json()["id"]


async def _google_chunk(upload_url: str, data: bytes, start: int, total: int) -> ChunkResult:
    """Send part of a file to a resumable session from the server.

    With no data it only asks how much Google has. Used when the browser can't reach
    Google directly (a firewall, an extension, or a CORS failure).
    """
    if not is_upload_url(upload_url):
        raise DriveError("Not a Google Drive upload address.")
    span = f"bytes {start}-{start + len(data) - 1}/{total}" if data else f"bytes */{total}"
    try:
        async with httpx.AsyncClient(timeout=60) as http:
            response = await http.put(upload_url, content=data, headers={"Content-Range": span})
    except httpx.HTTPError as exc:
        raise DriveError(f"Couldn't reach Google Drive: {exc}") from exc
    if response.status_code in (200, 201):
        return ChunkResult(done=True, file_id=response.json().get("id"), received=total)
    if response.status_code == 308:
        received = response.headers.get("range", "")  # "bytes=0-1234"
        upto = int(received.rsplit("-", 1)[-1]) + 1 if "-" in received else 0
        return ChunkResult(done=False, file_id=None, received=upto)
    raise DriveError(f"Drive upload failed ({response.status_code}): {response.text[:300]}")


class FakeDrive:
    """In-memory Drive for tests and local development.

    Upload sessions return ``fake-drive://<session>``; tests (or the local-only upload
    route) call :meth:`receive` with the bytes, as Google would.
    """

    def __init__(self, root_folder_id: str = "fake-root") -> None:
        """Start empty, with only the root folder."""
        self._root = root_folder_id
        self.folders: dict[str, tuple[str, str]] = {root_folder_id: ("Root", "")}
        self.files: dict[str, tuple[DriveFile, bytes]] = {}
        self.sessions: dict[str, tuple[str, str, int, str]] = {}
        self.partial: dict[str, bytearray] = {}
        self.completed: dict[str, str] = {}

    @property
    def root_folder_id(self) -> str:
        """The fake root folder."""
        return self._root

    async def create_folder(self, name: str, parent_id: str) -> str:
        """Record a folder."""
        folder_id = f"folder-{uuid.uuid4().hex[:12]}"
        self.folders[folder_id] = (name, parent_id)
        return folder_id

    async def start_upload(
        self, name: str, mime_type: str, size: int, parent_id: str, origin: str | None
    ) -> str:
        """Record a session; the "browser" then calls :meth:`receive`."""
        session_id = uuid.uuid4().hex
        self.sessions[session_id] = (name, mime_type, size, parent_id)
        return f"fake-drive://{session_id}"

    def receive(self, upload_url: str, data: bytes) -> DriveFile:
        """Finish an upload session, as Google does when the browser PUTs the file."""
        name, mime_type, _size, parent = self.sessions.pop(upload_url.removeprefix("fake-drive://"))
        return self._store(name, mime_type, data, parent)

    def _store(self, name: str, mime_type: str, data: bytes, parent_id: str) -> DriveFile:
        md5 = hashlib.md5(data).hexdigest()  # noqa: S324 - Drive's own checksum, not security
        file = DriveFile(
            f"file-{uuid.uuid4().hex[:12]}", name, mime_type, len(data), [parent_id], md5
        )
        self.files[file.id] = (file, data)
        return file

    async def upload_bytes(self, name: str, mime_type: str, data: bytes, parent_id: str) -> str:
        """Store a file."""
        return self._store(name, mime_type, data, parent_id).id

    async def get_file(self, file_id: str) -> DriveFile:
        """A stored file's details."""
        if file_id not in self.files:
            raise DriveError("File not found.")
        return self.files[file_id][0]

    async def download(self, file_id: str) -> bytes:
        """A stored file's contents."""
        if file_id not in self.files:
            raise DriveError("File not found.")
        return self.files[file_id][1]

    async def download_range(self, file_id: str, start: int, end: int) -> bytes:
        """Part of a stored file."""
        return (await self.download(file_id))[start : end + 1]

    async def list_in_folders(self, folder_ids: list[str]) -> list[DriveFile]:
        """Files directly inside any of these folders."""
        wanted = set(folder_ids)
        return [f for f, _ in self.files.values() if wanted & set(f.parents)]

    async def list_children(self, folder_ids: list[str]) -> list[DriveFile]:
        """Files and subfolders directly inside any of these folders."""
        wanted = set(folder_ids)
        folders = [
            DriveFile(folder_id, name, FOLDER_MIME, 0, [parent])
            for folder_id, (name, parent) in self.folders.items()
            if parent in wanted
        ]
        return folders + await self.list_in_folders(folder_ids)

    def drop(self, name: str, mime_type: str, data: bytes, parent_id: str) -> DriveFile:
        """Put a file in a folder directly, as someone using Drive would (tests)."""
        return self._store(name, mime_type, data, parent_id)

    async def upload_chunk(
        self, upload_url: str, data: bytes, start: int, total: int
    ) -> ChunkResult:
        """Relay part of an upload, as Google's resumable sessions behave."""
        session_id = upload_url.removeprefix("fake-drive://")
        if session_id in self.completed:
            return ChunkResult(done=True, file_id=self.completed[session_id], received=total)
        if session_id not in self.sessions:
            raise DriveError("Upload session not found.")
        buffer = self.partial.setdefault(session_id, bytearray())
        if data:
            if start != len(buffer):
                raise DriveError("Chunk out of order.")
            buffer.extend(data)
        if data and len(buffer) == total:
            file = self.receive(upload_url, bytes(buffer))
            self.completed[session_id] = file.id
            return ChunkResult(done=True, file_id=file.id, received=total)
        return ChunkResult(done=False, file_id=None, received=len(buffer))

    async def delete(self, file_id: str) -> None:
        """Forget a file or folder."""
        self.files.pop(file_id, None)
        self.folders.pop(file_id, None)

    async def rename(self, file_id: str, name: str) -> None:
        """Rename a folder or file."""
        if file_id in self.folders:
            self.folders[file_id] = (name, self.folders[file_id][1])
        elif file_id in self.files:
            file, data = self.files[file_id]
            file.name = name
        else:
            raise DriveError("File not found.")

    async def copy(self, file_id: str, name: str, parent_id: str) -> str:
        """Copy a stored file into a folder."""
        file, data = self.files.get(file_id, (None, b""))
        if file is None:
            raise DriveError("File not found.")
        return self._store(name, file.mime_type, data, parent_id).id


_client: DriveApi | None = None


def get_drive() -> DriveApi:
    """The Drive client: Google when configured, the in-memory fake on a local machine.

    Raises:
        DriveNotConfiguredError: outside local development without the Vercel variables.
    """
    global _client  # noqa: PLW0603 - process-wide singleton, swapped only in tests
    if _client is None:
        settings = get_settings()
        if settings.google_service_account_json and settings.b2b_drive_root_folder_id:
            _client = GoogleDrive(
                settings.google_service_account_json, settings.b2b_drive_root_folder_id
            )
        elif settings.app_env == "local":
            _client = FakeDrive()
        else:
            raise DriveNotConfiguredError(
                "Google Drive is not set up: add GOOGLE_SERVICE_ACCOUNT_JSON and "
                "B2B_DRIVE_ROOT_FOLDER_ID in Vercel, then redeploy."
            )
    return _client


def use_drive(client: DriveApi | None) -> None:
    """Swap the client (tests)."""
    global _client  # noqa: PLW0603
    _client = client
