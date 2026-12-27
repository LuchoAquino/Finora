"""The confirmation of a photo and the order of the category buttons (no Telegram, no database)."""

import datetime as dt
from decimal import Decimal

from finora.bot.handlers import _category_markup
from finora.bot.ui import PHOTO_CONFIRMED, main_method, photo_summary
from finora.categorize import CategorySuggester
from finora.db.models import Category
from finora.parsing import Draft

DAY = dt.date(2026, 12, 19)


def draft(description, amount, kind="expense", method="BCP Credit", hint="guessed by the AI", guess=None):
    return Draft(description, Decimal(amount), "USD", DAY, kind=kind, payment_method=method, method_hint=hint,
                 category_guess=guess, source="photo")  # fmt: skip


def test_photo_summary_shows_method_reason_and_odd_rows():
    drafts = [draft("BlaBlaCar Bus", "8.85"), draft("Anthropic", "24.16"), draft("Taxi", "5", method="Cash")]
    assert main_method(drafts) == ("BCP Credit", "guessed by the AI")
    text = photo_summary(drafts)
    assert "I read <b>3 transactions</b>" in text
    assert "BlaBlaCar Bus · −US$8.85" in text
    assert "Taxi · −US$5.00 · <i>Cash</i>" in text  # the one with a different method is marked
    assert "<b>BCP Credit</b> <i>(guessed by the AI)</i>" in text
    assert text.endswith("Are the payment method and the currency right?")
    assert photo_summary(drafts, PHOTO_CONFIRMED).endswith(PHOTO_CONFIRMED)


def test_photo_without_method_says_so():
    assert "not identified" in photo_summary([draft("Lidl", "0.90", method=None, hint=None)])


CATS = [
    Category(id=1, name="Food & Drinks", is_transfer=False),
    Category(id=2, name="Other", is_transfer=False),
    Category(id=3, name="Income", is_transfer=False),
    Category(id=4, name="Credit card payments", is_transfer=True),
    Category(id=5, name="Own transfer", is_transfer=True),
]


def button_names(markup):
    return [b.text for row in markup.inline_keyboard[:-1] for b in row]


def test_card_payment_can_star_a_transfer_category():
    d = draft("Pago Banca Movil", "25.46", kind="income", guess="Credit card payments")
    names = button_names(_category_markup("id", d, CATS, CategorySuggester([])))
    assert names[0] == "⭐ Credit card payments"
    assert names[-1] == "Own transfer"  # the transfer ones, last


def test_transfer_only_sees_transfer_categories():
    d = draft("BNP → N26", "10", kind="transfer")
    assert button_names(_category_markup("id", d, CATS, CategorySuggester([]))) == [
        "Credit card payments",
        "Own transfer",
    ]
