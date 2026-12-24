"""Lectores de estados de cuenta.

Los PDFs reales están en data/private/samples/ (git los ignora), así que los tests que los usan
se saltan solos en otra máquina. Los de las funciones auxiliares corren siempre.
"""

from decimal import Decimal
from pathlib import Path

import pytest

from finora.statements import UnknownStatement, bnp, read_statement, revolut
from finora.statements.base import euro_amount, last4

SAMPLES = Path("data/private/samples")

REAL = [
    ("bcp/bcp-cuentas.pdf", "BCP", "PEN"),
    ("n26/ESTADO-CUENTA-N26.pdf", "N26", "EUR"),
    ("bnp/ESTADO-CUENTA-BNP.pdf", "BNP Paribas", "EUR"),
    ("revolut/ESTADO-CUENTA-REVOLUT.pdf", "Revolut", "EUR"),
]


@pytest.mark.parametrize(("name", "bank", "currency"), REAL)
def test_real_statements_reconcile(name, bank, currency):
    path = SAMPLES / name
    if not path.exists():
        pytest.skip(f"muestra privada no disponible: {name}")
    st = read_statement(path.read_bytes())
    assert (st.bank, st.currency) == (bank, currency)
    assert st.lines and st.ok, [
        p for p in st.periods if not p.ok
    ]  # saldo inicial + movimientos = saldo final, en todos
    assert all(line.amount != 0 for line in st.lines)


def test_unknown_pdf_is_rejected():
    import pymupdf

    doc = pymupdf.open()
    doc.new_page().insert_text((50, 50), "Factura de la luz")
    with pytest.raises(UnknownStatement):
        read_statement(doc.tobytes())
    with pytest.raises(UnknownStatement):
        read_statement(b"esto no es un pdf")


def test_euro_amount_and_masked_cards():
    assert euro_amount("1.294,80") == Decimal("1294.80")
    assert euro_amount("1 294,80€") == Decimal("1294.80")
    assert last4("Carte : 400000******4321") == "4321"
    assert last4("FACTURE(S) CARTE 4000XXXXXXXX2468 DU 290426") == "2468"
    assert last4("IBAN FR7612345678901234567890123") is None  # un IBAN no es una tarjeta


def test_bank_descriptions_are_readable():
    assert bnp.describe("VIR SCT INST RECU /DE MME ANA PEREZ GOMEZ /REF 6DD8") == "Virement de Ana Perez Gomez"
    assert (
        bnp.describe("FACTURE(S) CARTE 4000XXXXXXXX2468 DU 290426 LIBRAIRIE CENTRALE REF0000000/")
        == "Librairie Centrale"
    )
    assert bnp.describe("PRLV SEPA FREE MOBILE ECH/290426 ID EMETTEUR/FR07") == "Free Mobile"
    assert revolut.describe("To Marie Dupont") == "Virement a Marie Dupont"
    assert revolut.describe("Paiement envoyé par JUAN CARLOS PEREZ GOMEZ") == "Virement de Juan Carlos Perez Gomez"
