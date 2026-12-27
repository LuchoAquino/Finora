"""Billing cycle of a credit card (Notion's "Billing cycle").

Rule from the BCP Visa schedule: the cycle closes on day `closing_day` (10) of each month, but if
that day is a Saturday or a Sunday, it closes on the Friday before.
A purchase belongs to the first closing on or after its date.

Finora stores the closing date (`statement_date`); the Sheet shows it as text.
Public holidays are not considered: in the 2025 and 2026 schedules no closing fell on one.
"""

from datetime import date, timedelta


def closing_date(year: int, month: int, closing_day: int = 10) -> date:
    """Closing date of that month's cycle, moved to Friday if it falls on a weekend."""
    d = date(year, month, closing_day)
    while d.weekday() >= 5:  # 5 = Saturday, 6 = Sunday
        d -= timedelta(days=1)
    return d


def statement_date(purchase: date, closing_day: int = 10) -> date:
    """Closing date of the cycle that a purchase made on `purchase` belongs to."""
    this_month = closing_date(purchase.year, purchase.month, closing_day)
    if purchase <= this_month:
        return this_month
    year, month = (purchase.year + 1, 1) if purchase.month == 12 else (purchase.year, purchase.month + 1)
    return closing_date(year, month, closing_day)
