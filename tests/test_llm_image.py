"""Fotos: qué medio de pago le toca a cada movimiento y cómo se limpian las respuestas del modelo.

No llaman a ninguna API: `_complete` se reemplaza por una respuesta fija, como si fuera el modelo.
"""

import asyncio
import datetime as dt
from decimal import Decimal

from finora import llm
from finora.config import Settings
from finora.llm import ImageExtraction, ImageMovement, extract_image, resolve_image_method
from finora.parsing import find_method

METHODS = {"N26": "EUR", "BNP Paribas": "EUR", "BCP": "PEN", "BCP Crédito": "PEN", "Efectivo": "EUR"}
CARDS = {"4821": "BNP Paribas"}
TODAY = dt.date(2026, 12, 21)


def movement(**kw) -> ImageMovement:
    return ImageMovement(**({"description": "Lidl", "amount": 7.72, "kind": "expense"} | kw))


def test_caption_wins_over_everything():
    m = movement(card_last4="4821", paid_in_cash=True, payment_method="BCP")
    assert resolve_image_method(m, METHODS, CARDS, "n26") == ("N26", "lo escribiste en el comentario")


def test_card_last4_matches_registered_card():
    assert resolve_image_method(movement(card_last4="****4821"), METHODS, CARDS, "") == (
        "BNP Paribas",
        "la imagen dice ****4821",
    )


def test_unknown_last4_falls_back_to_model_choice():
    assert resolve_image_method(movement(card_last4="9999", payment_method="N26"), METHODS, CARDS, "")[0] == "N26"


def test_cash_goes_to_efectivo():
    assert resolve_image_method(movement(paid_in_cash=True), METHODS, CARDS, "")[0] == "Efectivo"


def test_invented_method_is_dropped():
    assert resolve_image_method(movement(payment_method="Visa Oro"), METHODS, CARDS, "") == (None, None)


def test_find_method_ignores_punctuation_and_accents():
    assert find_method("pagado con la BCP crédito.", list(METHODS)) == "BCP Crédito"
    assert find_method("bcp", list(METHODS)) == "BCP"
    assert find_method("sin pista", list(METHODS)) is None


def run_image(monkeypatch, extraction: ImageExtraction, caption: str = ""):
    async def fake_complete(models, messages, schema, settings):
        return extraction

    monkeypatch.setattr(llm, "_complete", fake_complete)
    return asyncio.run(
        extract_image(b"img", "image/jpeg", caption, METHODS, CARDS, ["Groceries"], TODAY, Settings(), "abc")
    )


def test_receipt_keeps_only_the_total(monkeypatch):
    extraction = ImageExtraction(
        image_type="receipt",
        movements=[
            movement(card_last4="4821", currency="EUR", date=dt.date(2026, 12, 15), category="Groceries"),
            movement(description="Bananes", amount=1.79),  # un producto suelto: no debe colarse
        ],
    )
    [draft] = run_image(monkeypatch, extraction)
    assert (draft.description, draft.amount, draft.payment_method) == ("Lidl", Decimal("7.72"), "BNP Paribas")
    assert draft.method_hint == "la imagen dice ****4821"
    assert (draft.date, draft.source, draft.file_hash, draft.category_guess) == (
        dt.date(2026, 12, 15),
        "photo",
        "abc",
        "Groceries",
    )


def test_bank_screenshot_keeps_every_row(monkeypatch):
    extraction = ImageExtraction(
        image_type="bank_screenshot",
        movements=[
            movement(description="Uber", amount=18.5, raw_description="UBER *TRIP", payment_method="BCP Crédito"),
            movement(description="Devolución Saga", amount=40, kind="income", payment_method="BCP Crédito"),
        ],
    )
    drafts = run_image(monkeypatch, extraction)
    assert [(d.description, d.signed_amount, d.currency) for d in drafts] == [
        ("Uber", Decimal("-18.50"), "PEN"),  # sin moneda explícita: la del medio (BCP Crédito → soles)
        ("Devolución Saga", Decimal("40.00"), "PEN"),
    ]
    assert drafts[0].raw_text == "UBER *TRIP"


def test_other_images_give_nothing(monkeypatch):
    assert run_image(monkeypatch, ImageExtraction(image_type="other", movements=[movement()])) == []


class RateLimitError(Exception):  # mismo nombre que el error de LiteLLM
    pass


def test_retry_after_reads_groq_wait():
    msg = "Rate limit reached ... on input tokens per minute (ITPM): Limit 7000. Please try again in 15.454s."
    assert llm.retry_after_seconds(RateLimitError(msg)) == 15.454
    assert llm.retry_after_seconds(RateLimitError("Please try again in 7m12.5s")) == 432.5  # límite diario
    assert llm.retry_after_seconds(ValueError("try again in 3s")) is None


def test_zero_rows_are_dropped_not_fatal(monkeypatch):
    extraction = ImageExtraction(
        image_type="bank_screenshot",
        movements=[
            movement(description="Mant. cuenta", amount=0, payment_method="BCP", category="Bank fees"),
            movement(description="Impuesto ITF", amount=0.05, payment_method="BCP", currency="PEN"),
        ],
    )
    [draft] = run_image(monkeypatch, extraction)
    assert (draft.description, draft.signed_amount) == ("Impuesto ITF", Decimal("-0.05"))


def test_fix_year_when_image_has_no_year():
    today = dt.date(2026, 12, 22)
    assert llm.fix_year(dt.date(2025, 11, 30), today) == dt.date(2026, 11, 30)  # el modelo supuso 2025
    assert llm.fix_year(dt.date(2027, 12, 30), today) == dt.date(2025, 12, 30)  # futuro → año pasado
    assert llm.fix_year(dt.date(2026, 3, 1), today) == dt.date(2026, 3, 1)  # dentro de la ventana: no se toca
    assert llm.fix_year(dt.date(2026, 12, 24), today) == dt.date(2026, 12, 24)  # hasta 3 días adelante (husos)


def amounts(*pairs):
    return [llm.LabeledAmount(label=label, amount=amount) for label, amount in pairs]


def test_receipt_total_ignores_promotion_savings():
    lidl = amounts(("A payer", 0.90), ("Total éligible TR (T)", 0.90), ("Carte", 0.90),
                   ("Total Promotion", 7.24), ("vous avez économisé", 6.34), ("MONTANT", 0.90))  # fmt: skip
    assert llm.pick_receipt_total(lidl) == Decimal("0.90")


def test_receipt_total_with_cash_uses_total_not_cash_given():
    bakery = amounts(("TOTAL TTC", 3.80), ("ESPECES", 5.00), ("RENDU", 1.20))
    assert llm.pick_receipt_total(bakery) == Decimal("3.80")


def test_receipt_total_card_slip_beats_total_with_tax_label():
    mcdo = amounts(("S/Place Total (TVA INCL)", 10.00), ("CB Auto", 10.00), ("TVA A 10.00%", 0.91))
    assert llm.pick_receipt_total(mcdo) == Decimal("10.00")
    assert llm.pick_receipt_total(amounts(("TVA", 1.50), ("HT", 7.49))) is None


def test_currency_symbol_is_decided_in_code():
    assert llm.currency_from_symbol("$") == "USD"
    assert llm.currency_from_symbol("S/") == "PEN"
    assert llm.currency_from_symbol(" € ") == "EUR"
    assert llm.currency_from_symbol(None) is None


def test_screenshot_dollar_overrides_model_currency(monkeypatch):
    extraction = ImageExtraction(
        image_type="bank_screenshot",
        movements=[movement(description="BlaBlaCar", amount=8.85, currency="PEN", currency_symbol="$")],
    )
    [draft] = run_image(monkeypatch, extraction)
    assert draft.currency == "USD"


def test_receipt_amount_comes_from_labels(monkeypatch):
    extraction = ImageExtraction(
        image_type="receipt",
        movements=[movement(amount=7.24)],
        receipt_amounts=amounts(("Total Promotion", 7.24), ("A payer", 0.90)),
    )
    [draft] = run_image(monkeypatch, extraction)
    assert draft.amount == Decimal("0.90")
