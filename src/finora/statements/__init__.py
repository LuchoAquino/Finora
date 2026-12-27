"""Bank statement PDFs → checked transactions, without an LLM.

Each format has its own parser (bcp.py, bcp_card.py, n26.py, bnp.py, revolut.py) because each PDF is
built differently. But they all return the same thing, a `Statement`, and they all **check themselves**:
opening balance + transactions = the closing balance printed by the bank. If it doesn't add up, the
parser got it wrong (or the bank changed its format) and the bot saves NOTHING.

    pdf ──▶ read_statement() ──▶ which bank is it? (from its text) ──▶ that bank's parser
                                                                          │
                                         Statement(bank, currency, lines, periods ✅/❌)
"""

import pymupdf

from finora.statements import bcp, bcp_card, bnp, n26, revolut
from finora.statements.base import Period, Statement, StatementLine, UnknownStatement

__all__ = ["Period", "Statement", "StatementLine", "UnknownStatement", "detect_bank", "read_statement"]

# How I recognize each bank: a phrase that is always in its PDF.
SIGNATURES = (
    ("Estado de Cuenta de Ahorros", bcp),
    ("Estado de Cuenta Tarjeta Visa", bcp_card),
    ("N26 Bank", n26),
    ("BNP PARIBAS", bnp),
    ("Revolut Bank UAB", revolut),
)


def detect_bank(doc: pymupdf.Document):
    text = " ".join(" ".join(page.get_text().split()) for page in doc)  # BNP splits phrases across lines
    return next((parser for signature, parser in SIGNATURES if signature in text), None)


def read_statement(pdf: bytes) -> Statement:
    """Reads a bank statement PDF (in memory: it is never written to disk)."""
    try:
        doc = pymupdf.open(stream=pdf, filetype="pdf")
    except Exception as e:
        raise UnknownStatement("I couldn't open the PDF") from e
    parser = detect_bank(doc)
    if parser is None:
        raise UnknownStatement(
            "I don't recognize this PDF. I can read statements from BCP (savings and Visa card), "
            "N26, BNP Paribas and Revolut"
        )
    return parser.parse(doc)
