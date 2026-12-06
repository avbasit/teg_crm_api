"""Calendar arithmetic for due dates (Business Formation renewals, CT and VAT).

Months are calendar months held to the month end (requirements, 28 Nov 2026):
two months before 30 April is the last day of February.
"""

import calendar
from datetime import date


def add_months(day: date, months: int) -> date:
    """``day`` moved by ``months`` calendar months (negative goes back), held to the month end."""
    index = day.year * 12 + (day.month - 1) + months
    year, month = divmod(index, 12)
    month += 1
    return date(year, month, min(day.day, calendar.monthrange(year, month)[1]))


def next_quarterly(first: date, on_or_after: date) -> date:
    """The first of ``first``, ``first`` + 3 months, + 6 months... that is on or after a date."""
    step = 0
    due = first
    while due < on_or_after:
        step += 3
        due = add_months(first, step)
    return due
