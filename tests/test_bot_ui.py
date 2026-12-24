"""La confirmación de una foto y el orden de los botones de categoría (sin Telegram ni base de datos)."""

import datetime as dt
from decimal import Decimal

from finora.bot.handlers import _category_markup
from finora.bot.ui import PHOTO_CONFIRMED, main_method, photo_summary
from finora.categorize import CategorySuggester
from finora.db.models import Category
from finora.parsing import Draft

DAY = dt.date(2026, 12, 19)


def draft(description, amount, kind="expense", method="BCP Crédito", hint="lo dedujo la IA", guess=None):
    return Draft(description, Decimal(amount), "USD", DAY, kind=kind, payment_method=method, method_hint=hint,
                 category_guess=guess, source="photo")  # fmt: skip


def test_photo_summary_shows_method_reason_and_odd_rows():
    drafts = [draft("BlaBlaCar Bus", "8.85"), draft("Anthropic", "24.16"), draft("Taxi", "5", method="Efectivo")]
    assert main_method(drafts) == ("BCP Crédito", "lo dedujo la IA")
    text = photo_summary(drafts)
    assert "Leí <b>3 movimientos</b>" in text
    assert "BlaBlaCar Bus · US$ −8,85" in text
    assert "Taxi · US$ −5,00 · <i>Efectivo</i>" in text  # el que no es del medio principal se marca
    assert "<b>BCP Crédito</b> <i>(lo dedujo la IA)</i>" in text
    assert text.endswith("¿Es correcto el medio de pago?")
    assert photo_summary(drafts, PHOTO_CONFIRMED).endswith(PHOTO_CONFIRMED)


def test_photo_without_method_says_so():
    assert "no lo identifiqué" in photo_summary([draft("Lidl", "0.90", method=None, hint=None)])


CATS = [
    Category(id=1, name="Food & Drinks", is_transfer=False),
    Category(id=2, name="Other", is_transfer=False),
    Category(id=3, name="Abono", is_transfer=False),
    Category(id=4, name="Credit card payments", is_transfer=True),
    Category(id=5, name="Abono -> Tarjeta", is_transfer=True),
]


def button_names(markup):
    return [b.text for row in markup.inline_keyboard[:-1] for b in row]


def test_card_payment_can_star_a_transfer_category():
    d = draft("Pago Banca Movil", "25.46", kind="income", guess="Credit card payments")
    names = button_names(_category_markup("id", d, CATS, CategorySuggester([])))
    assert names[0] == "⭐ Credit card payments"
    assert names[-1] == "Abono -> Tarjeta"  # las de transferencia, al final


def test_transfer_only_sees_transfer_categories():
    d = draft("BNP → N26", "10", kind="transfer")
    assert button_names(_category_markup("id", d, CATS, CategorySuggester([]))) == [
        "Credit card payments",
        "Abono -> Tarjeta",
    ]
