"""BNP Paribas, "compte chèques" (euros). One "relevé" per period (25th to 25th), 1-2 pages each.

The text of this PDF comes out word by word and out of order, so it is read by **position**:

    x≈28 date │ x≈68 description (may continue in the rows below) │ x≈311 value date │ Débit │ Crédit
                                                                                ends at ≈446  ≈544

Check: opening SOLDE (CREDITEUR|DEBITEUR) AU + transactions = the relevé's closing SOLDE.
"""

import datetime as dt
import re
from decimal import Decimal

import pymupdf

from finora.statements.base import Period, Statement, StatementLine, euro_amount, last4, rows, titlecase

MONTHS = {m: i + 1 for i, m in enumerate(
    ["janvier", "février", "mars", "avril", "mai", "juin",
     "juillet", "août", "septembre", "octobre", "novembre", "décembre"]
)}  # fmt: skip
PERIOD = re.compile(r"du (\d{1,2}) (\w+) (\d{4}) au (\d{1,2}) (\w+) (\d{4})")
AMOUNT = re.compile(r"^\d{1,3}(?:\.\d{3})*,\d{2}$")
DAY_MONTH = re.compile(r"^(\d{2})\.(\d{2})$")
DESC_X, VALEUR_X = 60, 300  # the description lives between these two x
DEBIT_RIGHT, CREDIT_RIGHT = (400, 460), (500, 560)  # where an amount of each column ends


def _amount_in(row: list[tuple], column: tuple[int, int]) -> Decimal | None:
    return next((euro_amount(w[4]) for w in row if column[0] <= w[2] <= column[1] and AMOUNT.match(w[4])), None)


def _date(day_month: str, start: dt.date, end: dt.date) -> dt.date:
    """ "12.01" → the date with the year that puts it inside the relevé (which can span New Year)."""
    d, m = (int(x) for x in DAY_MONTH.match(day_month).groups())
    for year in (end.year, start.year):
        date = dt.date(year, m, d)
        if start - dt.timedelta(days=7) <= date <= end + dt.timedelta(days=7):
            return date
    return dt.date(end.year, m, d)


def describe(raw: str) -> str:
    """The bank's text → something readable. The original stays in `raw`."""
    if m := re.search(r"/DE (?:MME |MLLE |M\.? )?(.+?)(?: /|$)", raw):
        return f"Transfer from {titlecase(m[1].strip())}"
    if m := re.search(r"/BEN (?:MME |MLLE |M\.? )?(.+?)(?: /|$)", raw):
        return f"Transfer to {titlecase(m[1].strip())}"
    if m := re.match(r"PRLV SEPA (.+?)(?: ECH/| ID EMETTEUR|$)", raw):
        return titlecase(m[1].strip())
    if m := re.search(r"(?:CARTE \S+ )?DU \d{6} (.+)", raw):
        # Drop the references ("PAYLI0000000/") and the repeated amount ("2,00EUR").
        merchant = [w for w in m[1].split() if not re.search(r"\d{5,}|\d,\d{2}EUR", w)]
        return titlecase(" ".join(merchant).rstrip("/"))
    if raw.startswith("*COMMISSIONS") or "COTISATION" in raw:
        return "BNP fee (cotisation)"
    return titlecase(raw[:60])


def parse(doc: pymupdf.Document) -> Statement:
    statement = Statement(bank="BNP Paribas", currency="EUR")
    current: dict | None = None  # the relevé being read (it can take several pages)

    for page in doc:
        words = " ".join(w[4] for w in page.get_text("words"))
        period = PERIOD.search(words)
        if not period:
            continue
        start = dt.date(int(period[3]), MONTHS[period[2]], int(period[1]))
        end = dt.date(int(period[6]), MONTHS[period[5]], int(period[4]))
        in_table = False
        for row in rows(page):
            text = " ".join(w[4] for w in row)
            if text.startswith("Date") and "Débit" in text:
                in_table = True
                continue
            if not in_table:
                continue
            if row[0][1] > 780 or text.startswith(("BNP PARIBAS", "P. ")):
                break  # page footer
            debit, credit = _amount_in(row, DEBIT_RIGHT), _amount_in(row, CREDIT_RIGHT)
            if text.startswith("SOLDE"):
                balance = (credit or 0) - (debit or 0)
                if current is None or current["closing"] is not None:
                    current = {"start": start, "end": end, "opening": balance, "closing": None, "lines": []}
                else:
                    current["closing"] = balance
                    lines = current["lines"]
                    total = sum((x["amount"] for x in lines), Decimal(0))
                    statement.periods.append(Period(start, end, current["opening"], balance, total))
                    for x in lines:
                        raw = x["raw"].strip()
                        statement.lines.append(StatementLine(x["date"], describe(raw), raw, x["amount"], last4(raw)))
                continue
            if text.startswith("TOTAL DES OPERATIONS") or current is None:
                continue
            first = row[0]
            if first[0] < DESC_X and DAY_MONTH.match(first[4]):
                current["lines"].append(
                    {
                        "date": _date(first[4], start, end),
                        "amount": (credit or Decimal(0)) - (debit or Decimal(0)),
                        "raw": " ".join(w[4] for w in row if DESC_X <= w[0] < VALEUR_X),
                    }
                )
            elif current["lines"] and first[0] >= DESC_X and debit is None and credit is None:
                current["lines"][-1]["raw"] += " " + " ".join(w[4] for w in row if w[0] < VALEUR_X)
    return statement
