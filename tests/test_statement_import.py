"""Plan of a PDF: ✅ one to one, 🧺 groups, ➕ not logged (⭐ or ❓) and ➖ logged but not in the bank."""

import datetime as dt
from dataclasses import dataclass
from decimal import Decimal
from types import SimpleNamespace

from finora.bot.ui import duplicates_text, group_card, paginate, report_text, starred_text
from finora.categorize import CategorySuggester
from finora.importers.statement import Classifier, lookup_window, plan_import
from finora.statements import Statement
from finora.statements.base import Period, StatementLine

D = dt.date(2026, 3, 10)
CATS = [SimpleNamespace(id=i, name=n) for i, n in enumerate(["Groceries", "Bank fees", "Own transfer"], 1)]


@dataclass
class Tx:
    id: int
    date: dt.date
    amount: Decimal
    description: str = "Lidl"
    currency: str = "EUR"
    payment_method_id: int | None = 7


def statement():
    lines = [
        StatementLine(D, "Lidl", "LIDL 4343", Decimal("-21.11")),  # already logged
        StatementLine(D, "Fee", "*COMMISSIONS COTISATION", Decimal("-2.96")),  # bank rule
        StatementLine(D, "Transfer to Ana Gomez", "Ana Gomez · Virements sortants", Decimal("-20")),  # myself
        StatementLine(D, "Carrefour City", "CARREFOUR CITY", Decimal("-9.50")),  # similar in the history
        StatementLine(D, "Odd shop", "ODD SHOP", Decimal("-4.20")),  # no ⭐
        StatementLine(D, "Lavomatic", "LAVOMATIC 12", Decimal("-2")),  # these 3 were logged together: "Washing −5"
        StatementLine(D, "Lavomatic", "LAVOMATIC 12", Decimal("-2")),
        StatementLine(D, "Jeton Express", "JETON EXPRESS", Decimal("-1")),
    ]
    total = sum(x.amount for x in lines)
    return Statement("N26", "EUR", lines, [Period(D.replace(day=1), D, Decimal(100), 100 + total, total)])


EXISTING = [
    Tx(1, D, Decimal("-21.11")),
    Tx(2, D - dt.timedelta(days=1), Decimal("-5"), "Washing"),
    Tx(3, D - dt.timedelta(days=2), Decimal("-12.34"), "Kebab"),  # the bank doesn't have it
    Tx(4, D - dt.timedelta(days=2), Decimal("-12.34"), "Kebab", payment_method_id=9),  # another method: ignored
]


def test_plan_compares_statement_with_my_records():
    classifier = Classifier(CATS, CategorySuggester([("Carrefour", 1)]), ["Ana Gomez"])
    method = SimpleNamespace(id=7, name="N26")
    plan = plan_import(statement(), method, EXISTING, classifier, "h" * 64)

    assert [(d.description, t.id) for d, t in plan.duplicates] == [("Lidl", 1)]
    assert [(t.id, [d.signed_amount for d in ds]) for t, ds in plan.groups] == [
        (2, [Decimal("-2"), Decimal("-2"), Decimal("-1")])
    ]
    assert [(d.description, d.category_guess) for d, _ in plan.starred] == [
        ("Fee", "Bank fees"),
        ("Transfer to Ana Gomez", "Own transfer"),
        ("Carrefour City", "Groceries"),
    ]
    assert [d.description for d in plan.unsure] == ["Odd shop"]
    assert [t.id for t in plan.orphans] == [3]
    assert plan.missing == 4 and plan.stage == "report"
    first = plan.starred[0][0]
    assert (first.source, first.payment_method, first.signed_amount, first.raw_text) == (
        "pdf",
        "N26",
        Decimal("-2.96"),
        "*COMMISSIONS COTISATION",
    )
    assert all(d.duplicate_checked for d, _ in plan.starred)  # not asked again when saving

    report, pages = report_text(plan)
    assert pages == 1
    for expected in (
        "8 transactions",
        "✅ 1 match one to one",
        "🧺 1 of your entries combine 3 bank charges",
        "➕ 4 are in the bank",
        "➖ 1 you logged with N26",
        "<b>Washing</b> −€5.00 = Lavomatic −€2.00 + Lavomatic −€2.00 + Jeton Express −€1.00",
        "Kebab −€12.34",
    ):
        assert expected in report, expected
    assert "↔ <i>Lidl</i>" in duplicates_text(plan)[0]  # same date: it isn't repeated
    assert "Are these 3 charges your entry <b>Washing</b>" in group_card(plan)
    text, pages = starred_text(plan)
    assert pages == 1 and "⭐ <b>Bank fees</b> (1)" in text


def test_everything_matches():
    classifier = Classifier(CATS, CategorySuggester([]), [])
    st = statement()
    st.lines = st.lines[:1]
    plan = plan_import(st, SimpleNamespace(id=7, name="N26"), EXISTING[:1], classifier, "h" * 64)
    assert "🎉 Everything matches" in report_text(plan)[0]


def test_paginate_respects_telegram_limit():
    lines = [f"line {i:03d} " + "x" * 90 for i in range(100)]
    pages = paginate(lines, budget=3300)
    assert len(pages) > 1
    assert all(sum(len(x) + 1 for x in p) <= 3300 for p in pages)
    assert [x for p in pages for x in p] == lines  # none is lost or repeated


def test_card_statement_compares_each_currency_separately():
    lines = [
        StatementLine(D, "Cafe Sol", "CAFE SOL", Decimal("-5"), currency="USD"),
        StatementLine(D - dt.timedelta(days=20), "Spotify", "SPOTIFY", Decimal("-5"), currency="PEN"),
    ]
    periods = [Period(D.replace(day=1), D, Decimal(0), Decimal(-5), Decimal(-5), c) for c in ("PEN", "USD")]
    st = Statement("BCP Credit", "PEN", lines, periods)
    existing = [Tx(1, D, Decimal("-5"), "Café", currency="USD"), Tx(2, D, Decimal("-5"), "Bread", currency="PEN")]
    plan = plan_import(
        st, SimpleNamespace(id=7, name="BCP Credit"), existing, Classifier(CATS, CategorySuggester([]), []), "h"
    )
    assert [(d.description, t.id) for d, t in plan.duplicates] == [("Cafe Sol", 1)]
    assert [(d.description, d.currency) for d in plan.unsure] == [("Spotify", "PEN")]
    assert [t.id for t in plan.orphans] == [2]
    assert "the period adds up" in report_text(plan)[0]  # two currencies, but a single period
    # The purchase is earlier than the cycle: the search range has to reach it.
    assert lookup_window(st)[0] == D - dt.timedelta(days=23)
