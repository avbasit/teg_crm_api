"""Processing P4: the stage clock and the alert rule settings.

The clock counts **calendar** time in the current stage (decided 20 Dec 2026: no working
days, no holiday calendars), less any time the file spent On hold (client). Moving the file
(forward or back) starts the clock again. The stage's expected days (entered in days or
weeks) set the 100% mark:

* green below the amber threshold (80%), amber from it, red from 100%;
* "paused" while the file is On hold (client); nothing for closed files or stages without
  expected days.

Alert thresholds are kept in ``organization.settings.processing.alert_rules`` and edited in
Settings › Alert Rules (Super Admin). A threshold left empty switches that alert off.
"""

import copy
import math
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any

from app.models.processing import ProcessingFile
from app.services.processing_rules import local_date

CLOSED = ("completed", "withdrawn", "refused", "cancelled")
DAY = 86400

DEFAULT_RULES: dict[str, int | None] = {
    "sla_amber_pct": 80,
    "sla_red_pct": 100,
    "sla_hop_pct": 120,
    "sla_director_pct": 150,
    "docs_missing_cm_days": 7,
    "docs_missing_sales_days": 14,
    "doc_expiring_first_days": 30,
    "doc_expiring_second_days": 7,
    "doc_expired_hop": 1,
    "rfe_first_days": 7,
    "rfe_second_days": 2,
    "rfe_hop_days": 2,
    "idle_cm_days": 10,
    "idle_hop_days": 20,
    "snooze_max_days": 3,
    "payment_due_alert": 1,
    "payment_hop_days": 14,
}
"""Defaults from the spec's alert table (decided 20 Dec 2026). ``doc_expired_hop`` and
``payment_due_alert`` (Finance + sales owner on the due date, P5) are 1/0."""


def rules_of(settings: dict[str, Any] | None) -> dict[str, int | None]:
    """The organisation's alert rules, with defaults for anything not set."""
    saved = ((settings or {}).get("processing") or {}).get("alert_rules") or {}
    return {key: saved.get(key, default) for key, default in DEFAULT_RULES.items()}


def with_rules(settings: dict[str, Any] | None, rules: dict[str, int | None]) -> dict[str, Any]:
    """Organisation settings with new alert rules (a copy, so SQLAlchemy sees the change)."""
    updated = copy.deepcopy(settings or {})
    updated.setdefault("processing", {})["alert_rules"] = {
        key: rules.get(key) for key in DEFAULT_RULES
    }
    return updated


def active_seconds(file: ProcessingFile, now: datetime) -> float:
    """Clock time in the current stage, not counting On hold (client)."""
    elapsed = (now - file.stage_entered_at).total_seconds() - (file.paused_seconds or 0)
    if file.paused_at is not None:
        elapsed -= max(0.0, (now - max(file.paused_at, file.stage_entered_at)).total_seconds())
    return max(0.0, elapsed)


def stage_due(file: ProcessingFile, expected_days: int | None) -> date | None:
    """The stage's due date: the day it was entered + expected days + days paused."""
    if expected_days is None:
        return None
    paused_days = math.ceil((file.paused_seconds or 0) / DAY)
    return local_date(file.stage_entered_at) + timedelta(days=expected_days + paused_days)


def pause(file: ProcessingFile, now: datetime) -> None:
    """On hold (client): stop the clock."""
    if file.paused_at is None:
        file.paused_at = now


def resume(file: ProcessingFile, now: datetime) -> None:
    """Off hold: count the pause and move the stage's due date on by it."""
    if file.paused_at is None:
        return
    file.paused_seconds = int(
        (file.paused_seconds or 0)
        + max(0.0, (now - max(file.paused_at, file.stage_entered_at)).total_seconds())
    )
    file.paused_at = None
    stage = file.current_stage
    file.stage_due_on = stage_due(file, stage.expected_days if stage else None)


@dataclass
class Clock:
    """Where a file's stage clock stands."""

    level: str
    """none, green, amber, red or paused."""
    percent: int | None
    days_used: int
    expected_days: int | None


def clock(file: ProcessingFile, now: datetime, rules: dict[str, int | None]) -> Clock:
    """The file's stage clock against its stage's expected days."""
    used = active_seconds(file, now) / DAY
    stage = file.current_stage
    expected = stage.expected_days if stage else None
    if file.status in CLOSED or not expected:
        return Clock("none", None, int(used), expected)
    percent = int(used / expected * 100)
    if file.paused_at is not None:
        level = "paused"
    elif rules.get("sla_red_pct") is not None and percent >= (rules["sla_red_pct"] or 0):
        level = "red"
    elif rules.get("sla_amber_pct") is not None and percent >= (rules["sla_amber_pct"] or 0):
        level = "amber"
    else:
        level = "green"
    return Clock(level, percent, int(used), expected)
