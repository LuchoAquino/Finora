"""Estados de cuenta en PDF → movimientos verificados, sin LLM.

Cada banco tiene su propio lector (bcp.py, bcp_card.py, n26.py, bnp.py, revolut.py) porque cada PDF está
armado distinto. Pero todos devuelven lo mismo, un `Statement`, y todos se **autoverifican**:
saldo inicial + movimientos = saldo final que imprime el banco. Si no cuadra, el lector se
equivocó (o el banco cambió el formato) y el bot NO guarda nada.

    pdf ──▶ read_statement() ──▶ ¿de qué banco es? (por su texto) ──▶ lector de ese banco
                                                                          │
                                         Statement(bank, currency, lines, periods ✅/❌)
"""

import pymupdf

from finora.statements import bcp, bcp_card, bnp, n26, revolut
from finora.statements.base import Period, Statement, StatementLine, UnknownStatement

__all__ = ["Period", "Statement", "StatementLine", "UnknownStatement", "detect_bank", "read_statement"]

# Cómo reconozco cada banco: una frase que siempre está en su PDF.
SIGNATURES = (
    ("Estado de Cuenta de Ahorros", bcp),
    ("Estado de Cuenta Tarjeta Visa", bcp_card),
    ("N26 Bank", n26),
    ("BNP PARIBAS", bnp),
    ("Revolut Bank UAB", revolut),
)


def detect_bank(doc: pymupdf.Document):
    text = " ".join(" ".join(page.get_text().split()) for page in doc)  # BNP parte las frases en líneas
    return next((parser for signature, parser in SIGNATURES if signature in text), None)


def read_statement(pdf: bytes) -> Statement:
    """Lee un PDF de estado de cuenta (en memoria: nunca se escribe en disco)."""
    try:
        doc = pymupdf.open(stream=pdf, filetype="pdf")
    except Exception as e:
        raise UnknownStatement("No pude abrir el PDF") from e
    parser = detect_bank(doc)
    if parser is None:
        raise UnknownStatement(
            "No reconozco este PDF. Sé leer los estados de cuenta de BCP (ahorros y tarjeta Visa), "
            "N26, BNP Paribas y Revolut"
        )
    return parser.parse(doc)
