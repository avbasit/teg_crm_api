"""Marketing material for TEG staff (the Drive-mirrored library)."""

import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

LibraryKind = Literal[
    "folder", "pdf", "image", "video", "audio", "google", "office", "archive", "other"
]


class LibraryItemOut(BaseModel):
    """A folder or file. ``parent_id`` is ``None`` at the top level."""

    id: uuid.UUID
    parent_id: uuid.UUID | None
    is_folder: bool
    name: str
    mime_type: str | None
    kind: LibraryKind
    size_bytes: int | None
    source: Literal["upload", "drive"]
    updated_at: datetime
    downloadable: bool = Field(
        description="False for Google Docs/Sheets/Slides and very large files: open in Drive."
    )
    drive_url: str | None


class LibraryOut(BaseModel):
    """`GET /library`: every folder and file (Drive is checked first, every few minutes)."""

    synced_at: datetime | None
    problem: str | None
    folder_url: str | None
    max_upload_mb: int
    items: list[LibraryItemOut]


class LibraryFolderIn(BaseModel):
    """A new folder (``parent_id`` empty for the top level)."""

    name: str = Field(min_length=1, max_length=200)
    parent_id: uuid.UUID | None = None


class LibraryUploadStart(BaseModel):
    """Announce a file for a folder."""

    parent_id: uuid.UUID | None = None
    file_name: str = Field(min_length=1, max_length=255)
    mime_type: str = Field(default="", max_length=200)
    size_bytes: int = Field(gt=0)
