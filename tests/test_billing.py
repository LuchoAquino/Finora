from datetime import date

import pytest

from finora.billing import closing_date, statement_date

# Closing dates printed in the official schedules of the BCP Visa ("Cierre de Facturación 10").
BCP_CLOSINGS = {
    2025: [10, 10, 10, 10, 9, 10, 10, 8, 10, 10, 10, 10],
    2026: [9, 10, 10, 10, 8, 10, 10, 10, 10, 9, 10, 10],
}


@pytest.mark.parametrize("year", BCP_CLOSINGS)
def test_closing_dates_match_bcp_schedule(year):
    expected = [date(year, month, day) for month, day in enumerate(BCP_CLOSINGS[year], start=1)]
    assert [closing_date(year, month) for month in range(1, 13)] == expected


def test_purchase_on_closing_day_belongs_to_that_cycle():
    assert statement_date(date(2026, 8, 10)) == date(2026, 8, 10)


def test_purchase_after_early_closing_goes_to_next_cycle():
    # May 2026 closes on Friday 8 (the 10th is a Sunday): a purchase on the 9th goes to June's cycle.
    assert statement_date(date(2026, 5, 9)) == date(2026, 6, 10)


def test_december_purchase_rolls_into_january():
    # January 2026 closes on Friday 9 (the 10th is a Saturday).
    assert statement_date(date(2025, 12, 15)) == date(2026, 1, 9)
