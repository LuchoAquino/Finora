import datetime as dt
from decimal import Decimal

import pytest

from finora.parsing import method_aliases, quick_parse

TODAY = dt.date(2026, 12, 21)
METHODS = {
    "N26": "EUR",
    "BNP Paribas": "EUR",
    "Revolut": "EUR",
    "BCP": "PEN",
    "BCP Crédito": "USD",
    "Efectivo": "EUR",
}


def parse(text):
    return quick_parse(text, METHODS, TODAY)


def test_simple_expense_with_method():
    d = parse("lidl 14.60 n26")
    assert (d.description, d.amount, d.currency, d.payment_method, d.date, d.kind) == (
        "Lidl",
        Decimal("14.60"),
        "EUR",
        "N26",
        TODAY,
        "expense",
    )
    assert d.signed_amount == Decimal("-14.60")


def test_currency_word_wins_over_method_default():
    d = parse("almuerzo 18 soles efectivo ayer")
    assert (d.amount, d.currency, d.payment_method, d.date) == (
        Decimal("18.00"),
        "PEN",
        "Efectivo",
        dt.date(2026, 12, 20),
    )


def test_comma_decimal_and_euro_symbol():
    d = parse("Carrefour 21,21€ bnp")
    assert (d.description, d.amount, d.currency, d.payment_method) == (
        "Carrefour",
        Decimal("21.21"),
        "EUR",
        "BNP Paribas",
    )


def test_bcp_vs_bcp_credito():
    assert parse("netflix 18 bcp credito").payment_method == "BCP Crédito"
    assert parse("netflix 18 bcp crédito").payment_method == "BCP Crédito"
    assert parse("recarga 10 bcp").payment_method == "BCP"


def test_method_default_currency_when_no_currency_given():
    assert parse("google one 2.20 bcp credito").currency == "USD"


def test_plus_sign_means_income():
    d = parse("+500 sueldo bnp")
    assert (d.kind, d.signed_amount) == ("income", Decimal("500.00"))


def test_explicit_date():
    assert parse("cine 9 revolut 18/12").date == dt.date(2026, 12, 18)


def test_no_method_leaves_it_empty_and_uses_default_currency():
    d = parse("cafe 2.5")
    assert (d.payment_method, d.currency) == (None, "EUR")


@pytest.mark.parametrize(
    "text",
    [
        "ayer pagué 45 de uber y 12 de café",  # dos montos
        "pasé 10 de bnp a n26",  # transferencia
        "me devolvieron 20 de la cena",  # ingreso con contexto
        "lidl",  # sin monto
        "14.60",  # sin descripción
        "cosa 0",  # monto cero
    ],
)
def test_ambiguous_messages_go_to_llm(text):
    assert parse(text) is None


def test_aliases_prefer_longest_and_skip_shared_words():
    aliases = dict(method_aliases(list(METHODS)))
    assert aliases["bcp"] == "BCP"
    assert aliases["credito"] == "BCP Crédito"
    assert aliases["bnp"] == "BNP Paribas"
    assert aliases["cash"] == "Efectivo"
