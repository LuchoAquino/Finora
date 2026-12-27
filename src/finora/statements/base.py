"""What all the bank statement parsers share."""

import datetime as dt
import re
from dataclasses import dataclass, field
from decimal import Decimal

import pymupdf


class UnknownStatement(Exception):
    """The PDF is not a bank statement I can read."""


@dataclass
class StatementLine:
    """One transaction in the statement."""

    date: dt.date
    description: str  # short and readable: "Lidl", "Transfer from Ana Perez"
    raw: str  # the full text exactly as the bank prints it
    amount: Decimal  # signed: negative = money going out
    card_last4: str | None = None
    currency: str | None = None  # only if the PDF mixes currencies; otherwise, the `Statement`'s


@dataclass
class Period:
    """One month (or "relevé") of the PDF, with the balances the bank prints."""

    start: dt.date
    end: dt.date
    opening: Decimal
    closing: Decimal
    total: Decimal  # sum of the transactions I read in this period
    currency: str | None = None  # as in StatementLine: each currency is checked separately

    @property
    def ok(self) -> bool:
        """The self-check: opening balance + transactions = the bank's closing balance."""
        return self.opening + self.total == self.closing


@dataclass
class Statement:
    bank: str  # the name of the matching payment method: "BCP", "BCP Credit", "N26"…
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
    """French format: "1.294,80" or "1 294,80€" → Decimal("1294.80")."""
    clean = re.sub(r"[€\s  .]", "", text)
    return Decimal(clean.replace(",", "."))


def rows(page: pymupdf.Page, tolerance: float = 3) -> list[list[tuple]]:
    """The page's words grouped into rows (same height `y`), from left to right.

    Each word is (x0, y0, x1, y1, text, …). Two words go in the same row if their `y` differs by less
    than `tolerance` points.
    """
    result: list[list[tuple]] = []
    for word in sorted(page.get_text("words"), key=lambda w: (w[1], w[0])):
        if result and abs(result[-1][0][1] - word[1]) < tolerance:
            result[-1].append(word)
        else:
            result.append([word])
    return [sorted(r, key=lambda w: w[0]) for r in result]


def last4(text: str) -> str | None:
    """The last 4 digits of a masked card number: "400000******4321" → "4321"."""
    m = re.search(r"\d{0,6}[*X#]{4,}(\d{4})\b", text)  # it has to be masked: an IBAN doesn't count
    return m.group(1) if m else None


def titlecase(text: str) -> str:
    """ "LIDL 4343" → "Lidl 4343", but leaves text that already mixes upper and lower case alone."""
    return text.title() if text.isupper() else text
