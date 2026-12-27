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
    "BCP Credit": "USD",
    "Cash": "EUR",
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
    d = parse("lunch 18 soles cash yesterday")
    assert (d.amount, d.currency, d.payment_method, d.date) == (
        Decimal("18.00"),
        "PEN",
        "Cash",
        dt.date(2026, 12, 20),
    )
    assert d.description == "Lunch"
    # The same message in Spanish gives the same transaction.
    es = parse("almuerzo 18 soles efectivo ayer")
    assert (es.amount, es.currency, es.payment_method, es.date) == (d.amount, d.currency, d.payment_method, d.date)


def test_filler_words_do_not_end_up_in_the_description():
    d = parse("spent 7 dollars on coffee at the airport with n26")
    assert (d.description, d.amount, d.currency, d.payment_method) == ("Coffee airport", Decimal("7.00"), "USD", "N26")


def test_comma_decimal_and_euro_symbol():
    d = parse("Carrefour 21,21€ bnp")
    assert (d.description, d.amount, d.currency, d.payment_method) == (
        "Carrefour",
        Decimal("21.21"),
        "EUR",
        "BNP Paribas",
    )


def test_bcp_vs_bcp_credit():
    for text in ("netflix 18 bcp credit", "netflix 18 bcp credito", "netflix 18 bcp crédito"):
        assert parse(text).payment_method == "BCP Credit"
    assert parse("top up 10 bcp").payment_method == "BCP"


def test_method_default_currency_when_no_currency_given():
    assert parse("google one 2.20 bcp credit").currency == "USD"


def test_plus_sign_means_income():
    d = parse("+500 salary bnp")
    assert (d.kind, d.signed_amount) == ("income", Decimal("500.00"))


def test_explicit_date():
    assert parse("cinema 9 revolut 18/12").date == dt.date(2026, 12, 18)


def test_no_method_leaves_it_empty_and_uses_default_currency():
    d = parse("coffee 2.5")
    assert (d.payment_method, d.currency) == (None, "EUR")


@pytest.mark.parametrize(
    "text",
    [
        "yesterday 45 for an uber and 12 for coffee",  # two amounts
        "moved 10 from bnp to n26",  # a transfer
        "got 20 back from dinner",  # income that needs context
        "pasé 10 de bnp a n26",  # a transfer, in Spanish
        "me devolvieron 20 de la cena",  # income, in Spanish
        "lidl",  # no amount
        "14.60",  # no description
        "thing 0",  # zero amount
    ],
)
def test_ambiguous_messages_go_to_llm(text):
    assert parse(text) is None


def test_aliases_prefer_longest_and_skip_shared_words():
    aliases = dict(method_aliases(list(METHODS)))
    assert aliases["bcp"] == "BCP"
    assert aliases["credit"] == aliases["credito"] == "BCP Credit"
    assert aliases["bnp"] == "BNP Paribas"
    assert aliases["cash"] == aliases["efectivo"] == "Cash"
