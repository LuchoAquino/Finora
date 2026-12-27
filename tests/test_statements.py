"""Lectores de estados de cuenta.

Los PDFs reales están en data/private/samples/ (git los ignora), así que los tests que los usan
se saltan solos en otra máquina. Los de las funciones auxiliares corren siempre.
"""

import datetime as dt
from decimal import Decimal
from pathlib import Path

import pytest

from finora.categorize import rule_category
from finora.statements import UnknownStatement, bnp, read_statement, revolut
from finora.statements.base import euro_amount, last4

SAMPLES = Path("data/private/samples")

REAL = [
    ("bcp/bcp-cuentas.pdf", "BCP", "PEN"),
    ("bcp/tarjeta-8-9.pdf", "BCP Crédito", "PEN"),
    ("bcp/tarjeta-9-10.pdf", "BCP Crédito", "PEN"),
    ("bcp/tarjeta-10-11.pdf", "BCP Crédito", "PEN"),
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


def card_pdf(total_soles: str = "31.50") -> bytes:
    """Un estado de cuenta inventado con el formato de la tarjeta Visa del BCP."""
    import pymupdf

    page = pymupdf.open().new_page()

    def put(y: float, *words: tuple[float, str]) -> None:
        for x, text in words:
            page.insert_text((x, y), text, fontname="cour", fontsize=7.4)

    put(60, (45, "Estado de Cuenta Tarjeta Visa"))
    put(80, (380, "4000-00XX-XXXX-4321"), (480, "11/12/25"), (530, "10/01/26"))
    put(240, (137, "SALDO"), (164, "ANTERIOR"), (448, "20.00"), (505, "1,005.00"))
    put(260, (137, "ANA"), (159, "PEREZ"), (242, "400000XXXXXX4321"))
    put(
        270,
        (58, "02Ene"),
        (98, "30Dic"),
        (137, "EBN*SPOTIFY"),
        (238, "LIMA"),
        (299, "PE"),
        (378, "CONSUMO"),
        (448, "30.00"),
    )
    put(
        280, (58, "03Ene"), (98, "03Ene"), (137, "PAGO"), (159, "BANCA"), (186, "MOVIL"), (378, "PAGO"), (448, "20.00-")
    )
    put(
        290,
        (58, "05Ene"),
        (98, "04Ene"),
        (137, "CAFE"),
        (159, "SOL"),
        (238, "PARIS"),
        (299, "FR"),
        (378, "CONSUMO"),
        (505, "9.50"),
    )
    put(300, (146, "8,20"), (177, "EURO"), (391, "IN"))
    put(310, (137, "INTERESES"), (457, "1.50"), (510, ".27"))
    put(320, (137, "SUB"), (155, "TOTAL"), (448, "31.50"), (505, "1,014.77"))
    put(330, (137, "GASTO"), (164, "MENSUAL"), (199, "POR"), (216, "SEGURO"))
    put(340, (137, "MONTO"), (164, "TOTAL"), (190, "FACTURADO"), (448, total_soles), (499, "1,014.77"))
    put(350, (137, "Compras"), (448, "99.99"))  # lo que viene después del total no son movimientos
    return page.parent.tobytes()


def test_bcp_card_statement():
    st = read_statement(card_pdf())
    assert st.ok and st.bank == "BCP Crédito" and st.currencies == {"PEN", "USD"}
    # Consumo = gasto (negativo) y pago = abono; la fecha es la de consumo, aunque sea del año anterior.
    assert [(ln.date, ln.description, ln.currency, ln.amount) for ln in st.lines] == [
        (dt.date(2025, 12, 30), "Spotify", "PEN", Decimal("-30.00")),
        (dt.date(2026, 1, 3), "Pago tarjeta Visa", "PEN", Decimal("20.00")),
        (dt.date(2026, 1, 4), "Cafe Sol", "USD", Decimal("-9.50")),
        (dt.date(2026, 1, 10), "Intereses", "PEN", Decimal("-1.50")),
        (dt.date(2026, 1, 10), "Intereses", "USD", Decimal("-0.27")),
    ]
    assert st.lines[2].raw == "CAFE SOL PARIS FR · 8,20 EURO" and st.lines[0].card_last4 == "4321"
    assert [rule_category(st.lines[i].raw) for i in (1, 2, 3)] == ["Credit card payments", None, "Bank fees"]
    assert [(p.currency, p.opening, p.closing) for p in st.periods] == [
        ("PEN", Decimal("-20.00"), Decimal("-31.50")),
        ("USD", Decimal("-1005.00"), Decimal("-1014.77")),
    ]


def test_bcp_card_that_does_not_add_up_is_not_ok():
    st = read_statement(card_pdf(total_soles="31.49"))
    assert [p.ok for p in st.periods] == [False, True] and not st.ok
