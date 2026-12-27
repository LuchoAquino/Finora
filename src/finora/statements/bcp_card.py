"""BCP, Visa credit card: one cycle per PDF, with soles and dollars in the same table.

    processed  purchased  description             city  country  kind       soles   dollars
    02Ene      30Dic      EBN*SPOTIFY             LIMA    PE     CONSUMO    30.00
    03Ene      03Ene      PAGO DEUDA PENDIENTE TC                PAGO                 5.00-

- The **column** of the amount says the currency. Each currency has its own balance.
- The bank counts **debt**: a purchase adds to it and a payment ends in "-". Finora is the other way
  round (spending is negative), so every amount, balances included, is stored with the opposite sign.
- The date is the purchase date: it is the one I log.
- Interest, fees and insurance come without a date: they get the closing day.
- A purchase in another currency has the original amount below it ("8,20 EURO IN"): it goes to the raw text.
- Check, per currency: SALDO ANTERIOR + transactions = MONTO TOTAL FACTURADO.
"""

import datetime as dt
import re
from decimal import Decimal

import pymupdf

from finora.statements.base import Period, Statement, StatementLine, last4, rows, titlecase
from finora.statements.bcp import MONTHS, PERIOD

ROW_DATE = re.compile(r"^(\d{2})([A-Z][a-z]{2})$")
AMOUNT = re.compile(r"^(\d{0,3}(?:,\d{3})*\.\d{2})(-?)$")  # "30.00", ".50", "1,234.50-"
AMOUNTS_X = 440  # the two amount columns are to the right of this
DOLLARS_X = 490  # soles end at x≈470 and dollars at x≈523
CITY_X, KIND_X = 236, 370  # the description comes before the city, and the city before "CONSUMO"
ORIGINAL = re.compile(r"^([\d.,]+ [A-Z]+) IN$")

CARD_PAYMENT = re.compile(r"PAGO (BANCA MOVIL|DEUDA PENDIENTE)")
GATEWAY = re.compile(r"^(EBN|DLO|SUMUP|SQ|SP) ?\*\s*")  # the payment gateway says nothing: "EBN*SPOTIFY"
UNDATED = {"INTERESES": "Interest", "GASTO MENSUAL POR SEGURO DE DESGRAVAMEN": "Card insurance"}


def describe(raw: str) -> str:
    if CARD_PAYMENT.match(raw):
        return "Visa card payment"  # the same name as in the savings account
    return titlecase(" ".join(GATEWAY.sub("", raw).replace("*", " ").split()))


def _amounts(row: list[tuple]) -> dict[str, Decimal]:
    """{currency: amount} of a row, with Finora's sign (debt = negative)."""
    found = {}
    for word in row:
        if word[0] > AMOUNTS_X and (m := AMOUNT.match(word[4])):
            debt = Decimal(m[1].replace(",", ""))
            found["USD" if word[2] > DOLLARS_X else "PEN"] = debt if m[2] else -debt
    return found


def _text(row: list[tuple], start: float, end: float) -> str:
    return " ".join(w[4] for w in row if start < w[0] < end)


def parse(doc: pymupdf.Document) -> Statement:
    statement = Statement(bank="BCP Credit", currency="PEN")
    dates = [w[4] for w in doc[0].get_text("words") if PERIOD.match(w[4])]
    start, end = (dt.date(2000 + int(y), int(m), int(d)) for d, m, y in (x.split("/") for x in dates[:2]))

    opening: dict[str, Decimal] | None = None
    closing: dict[str, Decimal] | None = None
    card = None
    for row in (r for page in doc for r in rows(page)):
        text = _text(row, 0, AMOUNTS_X)
        if text == "SALDO ANTERIOR":
            opening = _amounts(row)
        elif opening is None or text == "SUB TOTAL":
            continue
        elif text == "MONTO TOTAL FACTURADO":
            closing = _amounts(row)
            break
        elif original := ORIGINAL.match(text):
            statement.lines[-1].raw += f" · {original[1]}"
        elif len(row) > 1 and ROW_DATE.match(row[0][4]) and (match := ROW_DATE.match(row[1][4])):
            month = MONTHS[match[2].upper()]
            date = dt.date(end.year if month <= end.month else end.year - 1, month, int(match[1]))
            name, place = _text(row, row[1][2], CITY_X), _text(row, CITY_X, KIND_X)
            for currency, amount in _amounts(row).items():
                raw = f"{name} {place}".strip()
                statement.lines.append(StatementLine(date, describe(name), raw, amount, card, currency))
        elif amounts := _amounts(row):  # INTERESES, COMISION…, GASTO MENSUAL POR SEGURO…
            for currency, amount in amounts.items():
                if amount:
                    statement.lines.append(
                        StatementLine(end, UNDATED.get(text, text.capitalize()), text, amount, card, currency)
                    )
        else:
            card = last4(text) or card
    if opening is None or closing is None:
        raise ValueError("Opening balance or total billed amount not found")

    zero = Decimal(0)  # an empty column is a zero balance
    for currency in ("PEN", "USD"):
        total = sum((ln.amount for ln in statement.lines if ln.currency == currency), zero)
        statement.periods.append(
            Period(start, end, opening.get(currency, zero), closing.get(currency, zero), total, currency)
        )
    return statement
