import csv
import io
from datetime import date
from decimal import Decimal

from finora.importers.notion import parse_rows

# Filas con la forma exacta del export de Notion (datos inventados).
SAMPLE = """﻿Expense,Amount,Billing cycle,Category,Currency,Date,Method of payment
Lidl,-14.60,,Food & Drinks (https://app.notion.com/p/Food-Drinks-abc?pvs=21),EUR,"September 12, 2026",N26
Google One,-2.20,August and September,Subscription (https://app.notion.com/p/Sub-def?pvs=21),USD,"August 25, 2026",Credit Card
Comida,-3.30,,Food & Drinks (https://app.notion.com/p/Food-Drinks-abc?pvs=21),EUR,"December 9, 2025",
"""


def _parse():
    text = SAMPLE.removeprefix("﻿")
    return parse_rows(csv.DictReader(io.StringIO(text)))


def test_parses_amount_as_signed_decimal():
    lidl = _parse()[0]
    assert lidl.amount == Decimal("-14.60")
    assert isinstance(lidl.amount, Decimal)


def test_strips_notion_link_from_category():
    assert [r.category for r in _parse()] == ["Food & Drinks", "Subscription", "Food & Drinks"]


def test_parses_english_dates():
    assert _parse()[0].date == date(2026, 9, 12)


def test_renames_payment_methods_and_keeps_empty_as_none():
    assert [r.payment_method for r in _parse()] == ["N26", "BCP Crédito", None]


def test_keeps_billing_cycle_text_only_when_present():
    rows = _parse()
    assert rows[0].billing_cycle_raw is None
    assert rows[1].billing_cycle_raw == "August and September"
