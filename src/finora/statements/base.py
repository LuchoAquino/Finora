"""Lo común a todos los lectores de estados de cuenta."""

import datetime as dt
import re
from dataclasses import dataclass, field
from decimal import Decimal

import pymupdf


class UnknownStatement(Exception):
    """El PDF no es un estado de cuenta que sepa leer."""


@dataclass
class StatementLine:
    """Un movimiento del estado de cuenta."""

    date: dt.date
    description: str  # corta y legible: "Lidl", "Virement de Ana Perez"
    raw: str  # el texto completo tal cual lo imprime el banco
    amount: Decimal  # con signo: negativo = sale dinero
    card_last4: str | None = None
    currency: str | None = None  # solo si el PDF mezcla monedas; si no, la del `Statement`


@dataclass
class Period:
    """Un mes (o relevé) del PDF, con los saldos que imprime el banco."""

    start: dt.date
    end: dt.date
    opening: Decimal
    closing: Decimal
    total: Decimal  # suma de los movimientos que leí en este periodo
    currency: str | None = None  # como en StatementLine: cada moneda se verifica por separado

    @property
    def ok(self) -> bool:
        """La autoverificación: saldo inicial + movimientos = saldo final del banco."""
        return self.opening + self.total == self.closing


@dataclass
class Statement:
    bank: str  # el nombre del medio de pago que le corresponde: "BCP", "BCP Crédito", "N26"…
    currency: str
    lines: list[StatementLine] = field(default_factory=list)
    periods: list[Period] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return bool(self.periods) and all(p.ok for p in self.periods)

    @property
    def currencies(self) -> set[str]:
        return {ln.currency or self.currency for ln in self.lines}

    @property
    def start(self) -> dt.date:
        return min(p.start for p in self.periods)

    @property
    def end(self) -> dt.date:
        return max(p.end for p in self.periods)


def euro_amount(text: str) -> Decimal:
    """Formato francés: "1.294,80" o "1 294,80€" → Decimal("1294.80")."""
    clean = re.sub(r"[€\s  .]", "", text)
    return Decimal(clean.replace(",", "."))


def rows(page: pymupdf.Page, tolerance: float = 3) -> list[list[tuple]]:
    """Las palabras de la página agrupadas en filas (misma altura `y`), de izquierda a derecha.

    Cada palabra es (x0, y0, x1, y1, texto, …). Dos palabras van en la misma fila si su `y`
    difiere menos que `tolerance` puntos.
    """
    result: list[list[tuple]] = []
    for word in sorted(page.get_text("words"), key=lambda w: (w[1], w[0])):
        if result and abs(result[-1][0][1] - word[1]) < tolerance:
            result[-1].append(word)
        else:
            result.append([word])
    return [sorted(r, key=lambda w: w[0]) for r in result]


def last4(text: str) -> str | None:
    """Los últimos 4 dígitos de un número de tarjeta enmascarado: "400000******4321" → "4321"."""
    m = re.search(r"\d{0,6}[*X#]{4,}(\d{4})\b", text)  # tiene que estar enmascarado: un IBAN no cuenta
    return m.group(1) if m else None


def titlecase(text: str) -> str:
    """ "LIDL 4343" → "Lidl 4343", pero deja tranquilo lo que ya viene en mayúsculas y minúsculas."""
    return text.title() if text.isupper() else text
