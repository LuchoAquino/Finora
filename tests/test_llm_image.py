"""Photos: which payment method each transaction gets and how the model's answers are cleaned up.

No API is called: `_complete` is replaced by a fixed answer, as if it were the model.
"""

import asyncio
import datetime as dt
from decimal import Decimal

from finora import llm
from finora.config import Settings
from finora.llm import ImageExtraction, ImageMovement, extract_image, resolve_image_method
from finora.llm_client import RateLimitError
from finora.parsing import find_method

METHODS = {"N26": "EUR", "BNP Paribas": "EUR", "BCP": "PEN", "BCP Credit": "PEN", "Cash": "EUR"}
CARDS = {"4821": "BNP Paribas"}
TODAY = dt.date(2026, 12, 21)


def movement(**kw) -> ImageMovement:
    return ImageMovement(**({"description": "Lidl", "amount": 7.72, "kind": "expense"} | kw))


def test_caption_wins_over_everything():
    m = movement(card_last4="4821", paid_in_cash=True, payment_method="BCP")
    assert resolve_image_method(m, METHODS, CARDS, "n26") == ("N26", "you wrote it in the caption")


def test_card_last4_matches_registered_card():
    assert resolve_image_method(movement(card_last4="****4821"), METHODS, CARDS, "") == (
        "BNP Paribas",
        "the image says ****4821",
    )


def test_unknown_last4_falls_back_to_model_choice():
    assert resolve_image_method(movement(card_last4="9999", payment_method="N26"), METHODS, CARDS, "")[0] == "N26"


def test_cash_goes_to_the_cash_method():
    assert resolve_image_method(movement(paid_in_cash=True), METHODS, CARDS, "")[0] == "Cash"


def test_invented_method_is_dropped():
    assert resolve_image_method(movement(payment_method="Visa Oro"), METHODS, CARDS, "") == (None, None)


def test_find_method_ignores_punctuation_and_accents():
    assert find_method("pagado con la BCP crédito.", list(METHODS)) == "BCP Credit"  # also in Spanish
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
            movement(description="Bananes", amount=1.79),  # a single product: it must not slip in
        ],
    )
    [draft] = run_image(monkeypatch, extraction)
    assert (draft.description, draft.amount, draft.payment_method) == ("Lidl", Decimal("7.72"), "BNP Paribas")
    assert draft.method_hint == "the image says ****4821"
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
            movement(description="Uber", amount=18.5, raw_description="UBER *TRIP", payment_method="BCP Credit"),
            movement(description="Refund Saga", amount=40, kind="income", payment_method="BCP Credit"),
        ],
    )
    drafts = run_image(monkeypatch, extraction)
    assert [(d.description, d.signed_amount, d.currency) for d in drafts] == [
        ("Uber", Decimal("-18.50"), "PEN"),  # no explicit currency: the method's (BCP Credit → soles)
        ("Refund Saga", Decimal("40.00"), "PEN"),
    ]
    assert drafts[0].raw_text == "UBER *TRIP"


def test_screenshot_currency_comes_from_the_symbol_not_from_the_guess(monkeypatch):
    rows = [
        movement(description="Bus", amount=8, currency="PEN", currency_symbol="$"),  # copied "$", guessed soles
        movement(description="Uber", amount=9, currency="EUR", currency_symbol="S/"),  # one screenshot can mix them
        movement(description="Taxi", amount=7, currency="PEN", payment_method="N26"),  # no symbol: N26 is in euros
    ]
    drafts = run_image(monkeypatch, ImageExtraction(image_type="bank_screenshot", movements=rows))
    assert [(d.currency, d.currency_explicit) for d in drafts] == [("USD", True), ("PEN", True), ("EUR", False)]
    # A receipt without a symbol and without a known method keeps the model's guess.
    [draft] = run_image(monkeypatch, ImageExtraction(image_type="receipt", movements=[movement(currency="PEN")]))
    assert draft.currency == "PEN"


def test_other_images_give_nothing(monkeypatch):
    assert run_image(monkeypatch, ImageExtraction(image_type="other", movements=[movement()])) == []


def test_retry_after_reads_groq_wait():
    msg = "Rate limit reached ... on input tokens per minute (ITPM): Limit 7000. Please try again in 15.454s."
    assert llm.retry_after_seconds(RateLimitError(msg)) == 15.454
    assert llm.retry_after_seconds(RateLimitError("Please try again in 7m12.5s")) == 432.5  # daily limit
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
    assert llm.fix_year(dt.date(2025, 11, 30), today) == dt.date(2026, 11, 30)  # the model guessed 2025
    assert llm.fix_year(dt.date(2027, 12, 30), today) == dt.date(2025, 12, 30)  # future → last year
    assert llm.fix_year(dt.date(2026, 3, 1), today) == dt.date(2026, 3, 1)  # inside the window: untouched
    assert llm.fix_year(dt.date(2026, 12, 24), today) == dt.date(2026, 12, 24)  # up to 3 days ahead (time zones)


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
