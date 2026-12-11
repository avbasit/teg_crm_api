"""Marketing material for TEG staff: a library mirrored from a Google Drive folder."""

import uuid
from datetime import datetime

from sqlalchemy import BigInteger, Boolean, DateTime, ForeignKey, Text
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, TimestampMixin, UuidPrimaryKeyMixin


class LibraryItem(UuidPrimaryKeyMixin, TimestampMixin, Base):
    """A file or folder under ``Staff Marketing Material`` on the Shared Drive."""

    __tablename__ = "library_items"

    organization_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("organizations.id")
    )
    drive_id: Mapped[str | None] = mapped_column(Text)
    parent_drive_id: Mapped[str] = mapped_column(Text)
    is_folder: Mapped[bool] = mapped_column(Boolean, default=False)
    name: Mapped[str] = mapped_column(Text)
    mime_type: Mapped[str | None] = mapped_column(Text)
    size_bytes: Mapped[int | None] = mapped_column(BigInteger)
    md5: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(Text, default="pending")
    source: Mapped[str] = mapped_column(Text)
    created_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id")
    )
    removed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
