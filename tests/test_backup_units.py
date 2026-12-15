"""Nightly backup script: names, upload in parts, 30-day pruning, restore comparison."""

import asyncio
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

from app.integrations.drive import FakeDrive

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import backup_drive  # noqa: E402

FOLDER = "fake-root"
NOW = datetime(2026, 12, 13, 23, 0, tzinfo=UTC)


def _put(drive: FakeDrive, name: str) -> None:
    drive.drop(name, "application/pgp-encrypted", b"x", FOLDER)


def test_names_round_trip():
    name = backup_drive.backup_name(NOW)
    assert name == "teg-crm-2026-12-13_2300.dump.gpg"
    assert backup_drive.backup_time(name) == NOW
    assert backup_drive.backup_time("notes.txt") is None
    assert backup_drive.backup_time("teg-crm-2026-12-13_2300.dump") is None


def test_upload_in_parts(tmp_path, monkeypatch):
    monkeypatch.setattr(backup_drive, "PART", 4)
    path = tmp_path / backup_drive.backup_name(NOW)
    path.write_bytes(b"0123456789")
    drive = FakeDrive()
    file_id = asyncio.run(backup_drive.upload(drive, path, FOLDER))
    stored, data = drive.files[file_id]
    assert (stored.name, data, stored.parents) == (path.name, b"0123456789", [FOLDER])


def test_prune_keeps_30_days_and_other_files():
    drive = FakeDrive()
    for days in (0, 1, 29, 31, 45):
        _put(drive, backup_drive.backup_name(NOW - timedelta(days=days)))
    _put(drive, "README.txt")
    trashed = asyncio.run(backup_drive.prune(drive, FOLDER, NOW, 30))
    assert sorted(trashed) == [
        backup_drive.backup_name(NOW - timedelta(days=45)),
        backup_drive.backup_name(NOW - timedelta(days=31)),
    ]
    left = sorted(f.name for f, _ in drive.files.values())
    assert "README.txt" in left
    assert len(left) == 4  # noqa: PLR2004


def test_prune_never_removes_the_newest_copy():
    drive = FakeDrive()
    _put(drive, backup_drive.backup_name(NOW - timedelta(days=60)))
    _put(drive, backup_drive.backup_name(NOW - timedelta(days=40)))
    trashed = asyncio.run(backup_drive.prune(drive, FOLDER, NOW, 30))
    assert trashed == [backup_drive.backup_name(NOW - timedelta(days=60))]
    assert len(drive.files) == 1


def test_compare_allows_small_growth_only():
    live = {"leads": 10_403, "job_runs": 5_000, "users": 3, "partners": 2}
    restored = {"leads": 10_403, "job_runs": 4_990, "users": 3}
    assert backup_drive.compare(live, restored) == ["partners: missing from the copy"]
    restored |= {"partners": 2, "leads": 9_000}
    assert backup_drive.compare(live, restored) == ["leads: live 10403, copy 9000"]


def test_drive_with_access_token_uses_it_and_never_signs():
    import pytest

    from app.integrations.drive import DriveError, GoogleDrive

    drive = GoogleDrive.with_access_token("token-from-github", "folder")
    assert drive.root_folder_id == "folder"
    assert asyncio.run(drive._access_token()) == "token-from-github"
    drive._token_expires = 0
    with pytest.raises(DriveError, match="expired"):
        asyncio.run(drive._access_token())


def test_script_prefers_the_access_token(monkeypatch):
    monkeypatch.setenv("BACKUP_DRIVE_FOLDER_ID", "folder")
    monkeypatch.setenv("GOOGLE_ACCESS_TOKEN", "abc")
    monkeypatch.delenv("GOOGLE_SERVICE_ACCOUNT_JSON", raising=False)
    drive, folder = backup_drive._drive()
    assert folder == "folder"
    assert asyncio.run(drive._access_token()) == "abc"
