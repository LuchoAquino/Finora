"""Revolut (euros). A single list for the whole requested period.

Amounts come WITHOUT a sign, in two columns (sortant / entrant) followed by the running balance:

    15 nov. 2025
    Sodexo                      ← description (1-2 lines)
    3,17€                       ← amount
    24,83€                      ← balance after the transaction
    À : Cafétéria Centrale …    ← details (counterparty, card)
    Carte : 400000******4321

The sign comes from the running balance: if previous balance − amount = new balance, money went out.
There is no need to know which column it is in, and each transaction is checked one by one.
At the end there is a "Renvoyé" section (returned operations) that doesn't change the balance: ignored.
"""

import datetime as dt
import re
from decimal import Decimal

import pymupdf

from finora.statements.base import Period, Statement, StatementLine, euro_amount, last4, titlecase

MONTHS = {"janv": 1, "févr": 2, "mars": 3, "avr": 4, "mai": 5, "juin": 6, "juil": 7, "août": 8, "sept": 9,
          "oct": 10, "nov": 11, "déc": 12}  # fmt: skip
DATE = re.compile(r"^(\d{1,2}) ([a-zéû]+)\.? (\d{4})$")
AMOUNT = re.compile(r"^-?\d{1,3}(?:[   .]\d{3})*,\d{2}€$")
PERIOD = re.compile(r"du (\d{1,2}) (\w+) (\d{4}) au (\d{1,2}) (\w+) (\d{4})")
LONG_MONTHS = {m: i + 1 for i, m in enumerate(
    ["janvier", "février", "mars", "avril", "mai", "juin",
     "juillet", "août", "septembre", "octobre", "novembre", "décembre"]
)}  # fmt: skip


class SignError(Exception):
    pass


def _date(line: str) -> dt.date:
    d, m, y = DATE.match(line).groups()
    return dt.date(int(y), MONTHS[m], int(d))


def describe(description: str) -> str:
    if m := re.match(r"(?:To|Virement à\s*:?)\s+(.+)", description):
        return f"Transfer to {titlecase(m[1].strip())}"
    if m := re.match(r"(?:Paiement envoyé par|Virement de\s*:?)\s+(.+)", description):
        return f"Transfer from {titlecase(m[1].strip())}"
    return titlecase(description)


def parse(doc: pymupdf.Document) -> Statement:
    lines = [ln.strip() for page in doc for ln in page.get_text().splitlines() if ln.strip()]
    statement = Statement(bank="Revolut", currency="EUR")

    summary = lines.index("Résumé du solde")
    opening, _out, _in, closing = [euro_amount(x) for x in lines[summary : summary + 20] if AMOUNT.match(x)][:4]
    header = next(x for x in lines if x.startswith("Transactions du compte"))
    p = PERIOD.search(header)
    start = dt.date(int(p[3]), LONG_MONTHS[p[2]], int(p[1]))
    end = dt.date(int(p[6]), LONG_MONTHS[p[5]], int(p[4]))

    k = lines.index(header) + 1
    stop = next((i for i, x in enumerate(lines) if x.startswith("Renvoyé de")), len(lines))
    balance = opening
    while k < stop:
        if not DATE.match(lines[k]):
            k += 1
            continue
        date, desc = _date(lines[k]), []
        k += 1
        while k < stop and not AMOUNT.match(lines[k]):
            desc.append(lines[k])
            k += 1
        amount, new_balance = euro_amount(lines[k]), euro_amount(lines[k + 1])
        k += 2
        details = []
        while k < stop and not DATE.match(lines[k]) and not lines[k].startswith(("IBAN", "Relevé EUR", "Date")):
            details.append(lines[k])
            k += 1
        if balance - amount == new_balance:
            signed = -amount
        elif balance + amount == new_balance:
            signed = amount
        else:
            raise SignError(f"The balance doesn't add up at the transaction of {date}: {' '.join(desc)}")
        balance = new_balance
        description = " ".join(desc)
        raw = " · ".join([description, *details])
        statement.lines.append(StatementLine(date, describe(description), raw, signed, last4(raw)))

    total = sum((x.amount for x in statement.lines), Decimal(0))
    statement.periods.append(Period(start, end, opening, closing, total))
    return statement
