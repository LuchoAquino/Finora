"""N26 (euros). Un PDF puede traer varios meses seguidos.

El texto sale ordenado, así que se lee por líneas (sin posiciones). Cada movimiento es un
bloque que termina en su monto con signo:

    LIDL 4343                         ← comercio o contraparte
    Mastercard • Courses alimentaires ← tipo · categoría de N26
    Date de valeur 11.01.2026
    11.01.2026                        ← fecha de reserva (la que uso)
    -1,90€

Verificación: cada mes trae una página "Vue d'ensemble" con Ancien solde, Transactions
sortantes/entrantes y Votre nouveau solde.
"""

import datetime as dt
import re
from decimal import Decimal

import pymupdf

from finora.statements.base import Period, Statement, StatementLine, euro_amount, titlecase

AMOUNT = re.compile(r"^([+-])(\d{1,3}(?:\.\d{3})*,\d{2})€$")
DATE = re.compile(r"^(\d{2})\.(\d{2})\.(\d{4})$")
NUMBER = re.compile(r"N° (\d{2})/(\d{4})")
SUMMARY = ("Ancien solde", "Transactions sortantes", "Transactions entrantes", "Votre nouveau solde")


def _amount(line: str) -> Decimal | None:
    m = AMOUNT.match(line)
    return euro_amount(m[2]) * (-1 if m[1] == "-" else 1) if m else None


def _date(line: str) -> dt.date:
    d, m, y = DATE.match(line).groups()
    return dt.date(int(y), int(m), int(d))


def _description(block: list[str]) -> str:
    name = block[0]
    if block[1:2] and block[1].startswith(("Revenus", "Virements")):  # transferencias: "Virement de X"
        verb = "de" if block[1].startswith("Revenus") else "a"
        return f"Virement {verb} {titlecase(name)}"
    return titlecase(name)


def parse(doc: pymupdf.Document) -> Statement:
    statement = Statement(bank="N26", currency="EUR")
    by_month: dict[tuple[int, int], list[StatementLine]] = {}
    summaries: dict[tuple[int, int], dict[str, Decimal]] = {}

    for page in doc:
        text = page.get_text()
        number = NUMBER.search(text)
        if not number:
            continue
        month = (int(number[2]), int(number[1]))
        lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
        if "Vue d’ensemble" in text or "Vue d'ensemble" in text:
            values = {}
            for i, ln in enumerate(lines[:-1]):
                if ln in SUMMARY and (value := _amount(lines[i + 1])) is not None:
                    values.setdefault(ln, value)
            summaries[month] = values
            continue
        if "Montant" not in lines:
            continue
        block: list[str] = []
        for ln in lines[lines.index("Montant") + 1 :]:
            if ln.startswith("Relevé de compte N°"):
                break
            amount = _amount(ln)
            if amount is None:
                block.append(ln)
                continue
            date = next(_date(b) for b in reversed(block) if DATE.match(b))
            raw = " · ".join(b for b in block if not b.startswith("Date de valeur") and not DATE.match(b))
            by_month.setdefault(month, []).append(StatementLine(date, _description(block), raw, amount))
            block = []

    for (year, month), values in sorted(summaries.items()):
        lines = by_month.get((year, month), [])
        start = dt.date(year, month, 1)
        end = (start + dt.timedelta(days=32)).replace(day=1) - dt.timedelta(days=1)
        statement.periods.append(
            Period(
                start,
                end,
                values["Ancien solde"],
                values["Votre nouveau solde"],
                sum((x.amount for x in lines), Decimal(0)),
            )
        )
        statement.lines += lines
    return statement
