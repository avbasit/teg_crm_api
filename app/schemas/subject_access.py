"""Subject access export (PR-DP4)."""

from pydantic import BaseModel

from app.schemas.processing_reports import ArchiveItem


class SubjectAccessPack(BaseModel):
    """`GET /leads/{id}/data-export`: the browser fetches the workbook and each file, then zips."""

    zip_name: str
    workbook_url: str
    items: list[ArchiveItem]
    index_text: str
